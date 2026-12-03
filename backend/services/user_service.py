import re

from psycopg2.extras import RealDictCursor

from backend.database.connection import get_conn, release_conn
from backend.models.role import PREDEFINED_ROLES
from backend.models.user import User


USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,100}$")


def normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValueError("Username is required")
    normalized = username.strip().lower()
    if not USERNAME_PATTERN.match(normalized):
        raise ValueError("Username must be 3-100 characters using letters, digits, dot, underscore, or hyphen")
    return normalized


def validate_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError("Password must be at least 12 characters")


def initialize_roles() -> None:
    """Ensure only the four predefined roles exist; never creates arbitrary roles."""
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            for role_name, description in PREDEFINED_ROLES:
                cur.execute(
                    """
                    INSERT INTO roles (role_name, description)
                    VALUES (%s, %s)
                    ON CONFLICT (role_name) DO NOTHING
                    """,
                    (role_name, description),
                )
        conn.commit()
    finally:
        release_conn(conn)


def get_role_id(role_name: str) -> int:
    if role_name not in {name for name, _ in PREDEFINED_ROLES}:
        raise ValueError("Invalid role")

    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM roles WHERE role_name = %s", (role_name,))
            row = cur.fetchone()
        if row is None:
            raise ValueError("RBAC migration has not been applied")
        return int(row[0])
    finally:
        release_conn(conn)


def create_user(username: str, password: str, role_name: str) -> User:
    normalized = normalize_username(username)
    validate_password(password)
    role_id = get_role_id(role_name)

    password_hash = User.hash_password(password)
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                INSERT INTO users (username, password_hash, role_id, is_active)
                VALUES (%s, %s, %s, TRUE)
                RETURNING id, username, password_hash, role_id, is_active,
                          created_at, updated_at, last_login
                """,
                (normalized, password_hash, role_id),
            )
            row = cur.fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)

    return User(
        id=row["id"],
        username=row["username"],
        password_hash=row["password_hash"],
        role_id=row["role_id"],
        role_name=role_name,
        is_active=row["is_active"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_login=row["last_login"],
    )


def get_active_admin_count() -> int:
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*)
                FROM users u
                JOIN roles r ON r.id = u.role_id
                WHERE r.role_name = 'Admin' AND u.is_active = TRUE
                """
            )
            return int(cur.fetchone()[0])
    finally:
        release_conn(conn)


def bootstrap_admin_account(username: str, password: str) -> bool:
    """Atomically create the first active Admin account or return False."""
    normalized = normalize_username(username)
    validate_password(password)
    password_hash = User.hash_password(password)

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                ("hospital_queue_initial_admin_bootstrap",),
            )
            cur.execute(
                """
                SELECT COUNT(*)
                FROM users u
                JOIN roles r ON r.id = u.role_id
                WHERE r.role_name = 'Admin' AND u.is_active = TRUE
                """
            )
            if int(cur.fetchone()["count"]) > 0:
                conn.rollback()
                return False

            cur.execute(
                """
                INSERT INTO roles (role_name, description)
                VALUES ('Admin', 'Full system administration access')
                ON CONFLICT (role_name) DO NOTHING
                """
            )
            cur.execute("SELECT id FROM roles WHERE role_name = 'Admin'")
            role_row = cur.fetchone()
            if role_row is None:
                raise RuntimeError("Admin role is unavailable")

            cur.execute(
                """
                INSERT INTO users (username, password_hash, role_id, is_active)
                VALUES (%s, %s, %s, TRUE)
                """,
                (normalized, password_hash, int(role_row["id"])),
            )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)
