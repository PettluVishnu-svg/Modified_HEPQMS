from contextlib import contextmanager

from psycopg2 import pool as pg_pool
from backend.config import Config
import psycopg2.extras

_pool: pg_pool.ThreadedConnectionPool = None
_production_pool: pg_pool.ThreadedConnectionPool = None
_test_pool: pg_pool.ThreadedConnectionPool = None
_pool_targets = {}
_active_pool_name = None

MIGRATION_LOCK_KEY = 0x4845514D534D4947
MIGRATION_APPLIED = "APPLIED"
MIGRATION_ALREADY_APPLIED = "ALREADY APPLIED"


def _parse_migration_filename(filename):
    import re

    match = re.fullmatch(r"(\d+)_([A-Za-z0-9][A-Za-z0-9_.-]*)\.sql", filename)
    if not match:
        raise ValueError(
            f"Malformed migration filename: {filename}. "
            "Expected <numeric_version>_<name>.sql"
        )
    return int(match.group(1)), filename


def _discover_migrations(migrations_dir):
    import os

    parsed = []
    seen_versions = {}
    for filename in os.listdir(migrations_dir):
        if not filename.lower().endswith(".sql"):
            continue
        version, parsed_name = _parse_migration_filename(filename)
        if version in seen_versions:
            raise ValueError(
                f"Duplicate migration version {version}: "
                f"{seen_versions[version]} and {parsed_name}"
            )
        seen_versions[version] = parsed_name
        parsed.append((version, parsed_name))

    return sorted(parsed, key=lambda item: item[0])


def _normalize_database_host(host):
    normalized = str(host or "").strip().lower().rstrip(".")
    if normalized in ("::1", "127.0.0.1", "localhost"):
        return "localhost"
    return normalized


def verify_test_database_target():
    """Fail closed unless test and production database identities are distinct."""
    production = Config.get_dsn(test=False)
    test = Config.get_dsn(test=True)

    if not test["dbname"]:
        raise RuntimeError(
            "TEST_DB_NAME is required; test operations are disabled until it is configured."
        )

    production_identity = (
        _normalize_database_host(production["host"]),
        int(production["port"]),
        str(production["dbname"]).strip(),
    )
    test_identity = (
        _normalize_database_host(test["host"]),
        int(test["port"]),
        str(test["dbname"]).strip(),
    )

    if production_identity == test_identity:
        raise RuntimeError(
            "Refusing test database operation: TEST_DB_NAME resolves to the production database."
        )


def _database_identity(dsn):
    return (
        _normalize_database_host(dsn["host"]),
        int(dsn["port"]),
        str(dsn["dbname"]).strip(),
    )


def _configured_identity(test=False):
    return _database_identity(Config.get_dsn(test=test))


def _initialize_named_pool(pool_name, dsn, minconn, maxconn):
    global _pool, _active_pool_name, _production_pool, _test_pool

    identity = _database_identity(dsn)
    existing = _pool_targets.get(pool_name)
    if existing is not None and existing != identity:
        raise RuntimeError(
            f"Refusing to replace {pool_name} connection pool with a different database."
        )

    existing_pool = _production_pool if pool_name == "production" else _test_pool
    if existing_pool is None:
        existing_pool = pg_pool.ThreadedConnectionPool(
            minconn=minconn,
            maxconn=maxconn,
            **dsn,
        )
        if pool_name == "production":
            _production_pool = existing_pool
        else:
            _test_pool = existing_pool
        _pool_targets[pool_name] = identity

    # Keep legacy get_conn() callers compatible while retaining named pools.
    _pool = existing_pool
    _active_pool_name = pool_name
    return existing_pool


def _get_named_pool(pool_name):
    if pool_name == "production":
        pool = _production_pool
    elif pool_name == "test":
        pool = _test_pool
    else:
        raise ValueError("Unknown connection pool")
    if pool is None:
        raise RuntimeError(f"{pool_name.capitalize()} connection pool is not initialized.")
    return pool


def _verify_connection_target(conn, expected_identity, pool_name):
    pool_identity = _pool_targets.get(pool_name)
    if pool_identity != expected_identity:
        raise RuntimeError(
            f"{pool_name.capitalize()} connection pool target is not the expected database."
        )

    with conn.cursor() as cur:
        cur.execute("SELECT current_database(), inet_server_port()")
        current_database, server_port = cur.fetchone()

    actual_identity = (
        expected_identity[0],
        int(server_port),
        str(current_database).strip(),
    )
    if actual_identity != expected_identity:
        raise RuntimeError(
            f"Refusing {pool_name} connection: active PostgreSQL database identity "
            "does not match the expected target."
        )


def verify_test_database_target_or_raise():
    verify_test_database_target()

def init_pool():
    """Initialize connection pool. Call once at app startup."""
    return _initialize_named_pool(
        "production", Config.get_dsn(), minconn=2, maxconn=10
    )

def init_test_pool():
    """Initialize pool pointing to test database."""
    verify_test_database_target()
    return _initialize_named_pool(
        "test", Config.get_dsn(test=True), minconn=1, maxconn=5
    )


def get_conn(pool_name=None):
    """Get a connection from the active or explicitly named pool."""
    selected_name = pool_name or _active_pool_name
    if selected_name is None:
        raise RuntimeError("No database connection pool is initialized.")
    if selected_name == "test":
        return get_test_conn()
    return _get_named_pool(selected_name).getconn()


def get_test_conn():
    """Get and verify a connection from the isolated test pool only."""
    verify_test_database_target()
    expected_identity = _configured_identity(test=True)
    pool = _get_named_pool("test")
    conn = pool.getconn()
    try:
        _verify_connection_target(conn, expected_identity, "test")
        return conn
    except Exception:
        pool.putconn(conn)
        raise


def get_production_conn():
    """Get a connection from the production/development pool only."""
    return _get_named_pool("production").getconn()

def release_conn(conn, pool_name=None):
    """Return a connection to the active or explicitly named pool."""
    selected_name = pool_name or _active_pool_name
    if selected_name is None:
        raise RuntimeError("No database connection pool is initialized.")
    if selected_name == "test":
        return release_test_conn(conn)
    _get_named_pool(selected_name).putconn(conn)


def release_test_conn(conn):
    """Return a connection explicitly to the isolated test pool."""
    _get_named_pool("test").putconn(conn)


def release_production_conn(conn):
    """Return a connection explicitly to the production/development pool."""
    _get_named_pool("production").putconn(conn)


@contextmanager
def connection_scope(pool_name=None):
    """Acquire, clean up, and release one connection safely.

    The selected pool name is captured before acquisition so a later change to
    the legacy active-pool selector cannot redirect this connection's release.
    Callers own commit decisions; this scope rolls back on failure and resets
    any unfinished transaction before returning the connection to its pool.
    """
    selected_name = pool_name or _active_pool_name
    if selected_name is None:
        raise RuntimeError("No database connection pool is initialized.")

    conn = None
    try:
        conn = get_conn(selected_name)
    except BaseException:
        # Acquisition failed, so there is no connection to release.
        raise

    try:
        yield conn
    except BaseException:
        try:
            conn.rollback()
        finally:
            release_conn(conn, pool_name=selected_name)
        raise
    else:
        try:
            # A committed transaction is already complete; otherwise this
            # clears read-only or otherwise unfinished work before release.
            conn.rollback()
        finally:
            release_conn(conn, pool_name=selected_name)

def execute_schema():
    """Run schema.sql against the current pool's database."""
    import os
    schema_path = os.path.join(os.path.dirname(__file__), "schema.sql")
    with open(schema_path, "r") as f:
        sql = f.read()
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
    finally:
        release_conn(conn)


def execute_migration(migration_name: str) -> str:
    """Apply one migration and return its committed status."""
    import os
    import hashlib
    migrations_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "migrations"))
    migration_path = os.path.abspath(os.path.join(migrations_dir, migration_name))

    if os.path.commonpath((migrations_dir, migration_path)) != os.path.abspath(migrations_dir):
        raise ValueError("Invalid migration path")
    if not os.path.isfile(migration_path):
        raise FileNotFoundError(f"Migration not found: {migration_name}")

    migration_name = os.path.basename(migration_path)
    discovered = _discover_migrations(migrations_dir)
    discovered_names = {name for _, name in discovered}
    if migration_name not in discovered_names:
        raise ValueError(f"Migration not found in migration set: {migration_name}")

    version = next(version for version, name in discovered if name == migration_name)
    with open(migration_path, "r", encoding="utf-8") as f:
        sql = f.read()
    checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # Transaction-level locks release automatically on commit or rollback.
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    migration_name VARCHAR(255) PRIMARY KEY,
                    checksum CHAR(64) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )

            cur.execute("SELECT migration_name FROM schema_migrations")
            applied_names = {row[0] for row in cur.fetchall()}
            applied_versions = []
            for applied_name in applied_names:
                applied_version, _ = _parse_migration_filename(applied_name)
                applied_versions.append(applied_version)
            if any(applied_version > version for applied_version in applied_versions):
                raise RuntimeError(
                    "Out-of-order migration refused; a newer migration is already applied."
                )

            cur.execute(
                "SELECT checksum FROM schema_migrations WHERE migration_name = %s",
                (migration_name,),
            )
            existing = cur.fetchone()
            if existing:
                if existing[0] != checksum:
                    raise RuntimeError(
                        f"Migration checksum mismatch for {migration_name}; refusing to apply."
                    )
                conn.commit()
                return MIGRATION_ALREADY_APPLIED

            prior_names = [
                name for prior_version, name in discovered
                if prior_version < version
            ]
            missing_prior = [name for name in prior_names if name not in applied_names]
            if missing_prior:
                raise RuntimeError(
                    "Out-of-order migration refused; missing prior migrations: "
                    + ", ".join(missing_prior)
                )

            cur.execute(sql)
            cur.execute(
                """
                INSERT INTO schema_migrations (migration_name, checksum)
                VALUES (%s, %s)
                ON CONFLICT (migration_name) DO NOTHING
                """,
                (migration_name, checksum),
            )
        conn.commit()
        return MIGRATION_APPLIED
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)
