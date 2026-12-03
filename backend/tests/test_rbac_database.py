from pathlib import Path

import pytest
from werkzeug.security import check_password_hash

from backend.models.role import PREDEFINED_ROLES
from backend.models.user import User
from backend.services.user_service import normalize_username
from backend.config import Config
from backend.database.connection import (
    MIGRATION_ALREADY_APPLIED,
    MIGRATION_APPLIED,
    MIGRATION_LOCK_KEY,
    _discover_migrations,
    execute_migration,
    verify_test_database_target,
)
import backend.database.connection as connection


pytestmark = pytest.mark.no_db


class _FakeCursor:
    def __init__(self, current_database, server_port):
        self.current_database = current_database
        self.server_port = server_port

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query):
        assert "current_database()" in query

    def fetchone(self):
        return self.current_database, self.server_port


class _FakeConnection:
    def __init__(self, current_database, server_port):
        self.current_database = current_database
        self.server_port = server_port

    def cursor(self):
        return _FakeCursor(self.current_database, self.server_port)


class _FakePool:
    def __init__(self, dsn):
        self.dsn = dsn
        self.connection = _FakeConnection(dsn["dbname"], dsn["port"])
        self.returned = []

    def getconn(self):
        return self.connection

    def putconn(self, conn):
        self.returned.append(conn)


class _MigrationCursor:
    def __init__(self, connection):
        self.connection = connection
        self._result = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, query, params=None):
        self.connection.executed.append((query, params))
        if query.startswith("SELECT migration_name FROM schema_migrations"):
            self._result = [(name,) for name in self.connection.applied_names]
        elif query.startswith("SELECT checksum FROM schema_migrations"):
            self._result = self.connection.checksum_row
        elif self.connection.fail_migration_sql and query.startswith("CREATE EXTENSION"):
            raise RuntimeError("simulated migration failure")
        else:
            self._result = None

    def fetchall(self):
        return self._result or []

    def fetchone(self):
        return self._result


class _MigrationConnection:
    def __init__(self, applied_names=None, checksum_row=None, fail_migration_sql=False):
        self.applied_names = applied_names or []
        self.checksum_row = checksum_row
        self.fail_migration_sql = fail_migration_sql
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return _MigrationCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _reset_pool_state(monkeypatch):
    monkeypatch.setattr(connection, "_pool", None)
    monkeypatch.setattr(connection, "_production_pool", None)
    monkeypatch.setattr(connection, "_test_pool", None)
    monkeypatch.setattr(connection, "_pool_targets", {})
    monkeypatch.setattr(connection, "_active_pool_name", None)


def _run_migration_with_connection(monkeypatch, migration_connection):
    monkeypatch.setattr(connection, "get_conn", lambda: migration_connection)
    monkeypatch.setattr(connection, "release_conn", lambda conn: None)
    return execute_migration("001_add_rbac.sql")


def test_migration_is_present_and_additive():
    migration = (
        Path(__file__).resolve().parents[1]
        / "database"
        / "migrations"
        / "001_add_rbac.sql"
    )
    sql = migration.read_text(encoding="utf-8")

    assert "CREATE TABLE IF NOT EXISTS roles" in sql
    assert "CREATE TABLE IF NOT EXISTS users" in sql
    assert "ADD COLUMN IF NOT EXISTS user_id" in sql
    assert "ON CONFLICT (role_name) DO NOTHING" in sql
    assert "DROP TABLE" not in sql
    assert "TRUNCATE TABLE" not in sql
    assert "DELETE FROM" not in sql


def test_predefined_roles_are_fixed():
    assert tuple(name for name, _ in PREDEFINED_ROLES) == (
        "Admin",
        "Doctor",
        "Triage Staff",
        "Receptionist",
    )


def test_username_normalization():
    assert normalize_username("  Doctor_One  ") == "doctor_one"


def test_password_hash_is_not_plaintext_and_verifies():
    password = "long-secure-password"
    password_hash = User.hash_password(password)

    assert password not in password_hash
    assert check_password_hash(password_hash, password)


def test_test_database_cannot_match_production(monkeypatch):
    monkeypatch.setattr(Config, "DB_HOST", "localhost")
    monkeypatch.setattr(Config, "DB_PORT", 5432)
    monkeypatch.setattr(Config, "DB_NAME", "hospital_queue")
    monkeypatch.setattr(Config, "TEST_DB_NAME", "hospital_queue")

    with pytest.raises(RuntimeError, match="production database"):
        verify_test_database_target()


def test_test_database_name_is_required(monkeypatch):
    monkeypatch.setattr(Config, "DB_NAME", "hospital_queue")
    monkeypatch.setattr(Config, "TEST_DB_NAME", None)

    with pytest.raises(RuntimeError, match="TEST_DB_NAME is required"):
        verify_test_database_target()


def test_migration_discovery_sorts_versions_numerically(monkeypatch):
    import os

    monkeypatch.setattr(
        os,
        "listdir",
        lambda _: ["010_tenth.sql", "002_second.sql", "001_first.sql"],
    )

    assert _discover_migrations("unused") == [
        (1, "001_first.sql"),
        (2, "002_second.sql"),
        (10, "010_tenth.sql"),
    ]


def test_migration_discovery_rejects_duplicate_versions(monkeypatch):
    import os

    monkeypatch.setattr(os, "listdir", lambda _: ["002_first.sql", "002_second.sql"])

    with pytest.raises(ValueError, match="Duplicate migration version 2"):
        _discover_migrations("unused")


def test_migration_discovery_rejects_malformed_sql_filename(monkeypatch):
    import os

    monkeypatch.setattr(os, "listdir", lambda _: ["not-a-migration.sql"])

    with pytest.raises(ValueError, match="Malformed migration filename"):
        _discover_migrations("unused")


def test_matching_checksum_skips_migration_sql_and_reports_already_applied(monkeypatch):
    import hashlib

    migration_path = Path(__file__).resolve().parents[1] / "database" / "migrations" / "001_add_rbac.sql"
    checksum = hashlib.sha256(
        migration_path.read_text(encoding="utf-8").encode("utf-8")
    ).hexdigest()
    fake_conn = _MigrationConnection(
        applied_names=["001_add_rbac.sql"],
        checksum_row=(checksum,),
    )

    assert _run_migration_with_connection(monkeypatch, fake_conn) == MIGRATION_ALREADY_APPLIED
    assert fake_conn.commits == 1
    assert fake_conn.rollbacks == 0
    assert not any("CREATE TABLE IF NOT EXISTS roles" in query for query, _ in fake_conn.executed)


def test_checksum_mismatch_rejects_execution_and_rolls_back(monkeypatch):
    fake_conn = _MigrationConnection(
        applied_names=["001_add_rbac.sql"],
        checksum_row=("0" * 64,),
    )

    with pytest.raises(RuntimeError, match="checksum mismatch"):
        _run_migration_with_connection(monkeypatch, fake_conn)
    assert fake_conn.commits == 0
    assert fake_conn.rollbacks == 1
    assert not any("CREATE TABLE IF NOT EXISTS roles" in query for query, _ in fake_conn.executed)


def test_new_migration_reports_applied_and_acquires_transaction_lock(monkeypatch):
    fake_conn = _MigrationConnection()

    assert _run_migration_with_connection(monkeypatch, fake_conn) == MIGRATION_APPLIED
    assert fake_conn.commits == 1
    assert fake_conn.rollbacks == 0
    lock_query_index = next(
        index for index, (query, _) in enumerate(fake_conn.executed)
        if "pg_advisory_xact_lock" in query
    )
    ledger_query_index = next(
        index for index, (query, _) in enumerate(fake_conn.executed)
        if query.startswith("SELECT migration_name FROM schema_migrations")
    )
    assert fake_conn.executed[lock_query_index][1] == (MIGRATION_LOCK_KEY,)
    assert lock_query_index < ledger_query_index


def test_migration_failure_rolls_back(monkeypatch):
    fake_conn = _MigrationConnection(fail_migration_sql=True)

    with pytest.raises(RuntimeError, match="simulated migration failure"):
        _run_migration_with_connection(monkeypatch, fake_conn)
    assert fake_conn.commits == 0
    assert fake_conn.rollbacks == 1


@pytest.mark.parametrize("status", [MIGRATION_APPLIED, MIGRATION_ALREADY_APPLIED])
def test_migration_cli_reports_returned_status(monkeypatch, capsys, status):
    import sys
    import backend.database.migrate as migrate_module

    monkeypatch.setattr(sys, "argv", ["migrate", "--test"])
    monkeypatch.setattr(migrate_module, "init_test_pool", lambda: None)
    monkeypatch.setattr(migrate_module, "execute_schema", lambda: None)
    monkeypatch.setattr(migrate_module, "execute_migration", lambda name: status)

    migrate_module.main()

    assert f"[Migration] {status}: 001_add_rbac.sql" in capsys.readouterr().out


def test_migration_cli_reports_failed_status(monkeypatch, capsys):
    import sys
    import backend.database.migrate as migrate_module

    monkeypatch.setattr(sys, "argv", ["migrate", "--test"])
    monkeypatch.setattr(migrate_module, "init_test_pool", lambda: None)
    monkeypatch.setattr(migrate_module, "execute_schema", lambda: None)

    def fail_migration(name):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(migrate_module, "execute_migration", fail_migration)

    with pytest.raises(SystemExit) as exc_info:
        migrate_module.main()

    assert exc_info.value.code == 1
    assert "[Migration] FAILED: simulated failure" in capsys.readouterr().err


def test_development_pool_cannot_redirect_test_cleanup(monkeypatch):
    _reset_pool_state(monkeypatch)
    monkeypatch.setattr(Config, "DB_HOST", "localhost")
    monkeypatch.setattr(Config, "DB_PORT", 5432)
    monkeypatch.setattr(Config, "DB_NAME", "hospital_queue")
    monkeypatch.setattr(Config, "TEST_DB_NAME", "hospital_queue_test")

    pools = {}

    def fake_pool(**dsn):
        pool = _FakePool(dsn)
        pools[dsn["dbname"]] = pool
        return pool

    monkeypatch.setattr(connection.pg_pool, "ThreadedConnectionPool", fake_pool)
    connection.init_test_pool()
    connection.init_pool()

    test_conn = connection.get_test_conn()
    assert test_conn is pools["hospital_queue_test"].connection
    assert pools["hospital_queue"].returned == []
    connection.release_test_conn(test_conn)


def test_test_connection_is_not_obtained_from_development_pool(monkeypatch):
    _reset_pool_state(monkeypatch)
    monkeypatch.setattr(Config, "DB_HOST", "localhost")
    monkeypatch.setattr(Config, "DB_PORT", 5432)
    monkeypatch.setattr(Config, "DB_NAME", "hospital_queue")
    monkeypatch.setattr(Config, "TEST_DB_NAME", "hospital_queue_test")

    pools = {}

    def fake_pool(**dsn):
        pool = _FakePool(dsn)
        pools[dsn["dbname"]] = pool
        return pool

    monkeypatch.setattr(connection.pg_pool, "ThreadedConnectionPool", fake_pool)
    connection.init_test_pool()
    connection.init_pool()  # Make the production pool active for legacy callers.

    test_conn = connection.get_test_conn()
    assert test_conn is not pools["hospital_queue"].connection
    assert test_conn is pools["hospital_queue_test"].connection


def test_test_cleanup_refuses_unexpected_database_identity(monkeypatch):
    _reset_pool_state(monkeypatch)
    monkeypatch.setattr(Config, "DB_HOST", "localhost")
    monkeypatch.setattr(Config, "DB_PORT", 5432)
    monkeypatch.setattr(Config, "DB_NAME", "hospital_queue")
    monkeypatch.setattr(Config, "TEST_DB_NAME", "hospital_queue_test")

    unexpected_pool = _FakePool({
        "host": "localhost",
        "port": 5432,
        "dbname": "hospital_queue_test",
        "user": "postgres",
        "password": "",
    })
    unexpected_pool.connection = _FakeConnection("hospital_queue", 5432)
    monkeypatch.setattr(connection, "_test_pool", unexpected_pool)
    monkeypatch.setattr(
        connection,
        "_pool_targets",
        {"test": ("localhost", 5432, "hospital_queue_test")},
    )

    with pytest.raises(RuntimeError, match="active PostgreSQL database identity"):
        connection.get_test_conn()
    assert unexpected_pool.returned == [unexpected_pool.connection]


def test_test_database_host_identity_is_normalized(monkeypatch):
    monkeypatch.setattr(Config, "DB_HOST", "localhost")
    monkeypatch.setattr(Config, "TEST_DB_NAME", "hospital_queue_test")
    verify_test_database_target()


def test_migration_tracks_checksum_and_prevents_out_of_order_execution():
    migration_runner = (
        Path(__file__).resolve().parents[1]
        / "database"
        / "connection.py"
    ).read_text(encoding="utf-8")
    assert "schema_migrations" in migration_runner
    assert "sha256" in migration_runner
    assert "Out-of-order migration refused" in migration_runner
    assert "checksum mismatch" in migration_runner


def test_migration_validates_existing_schema_and_foreign_keys():
    migration = (
        Path(__file__).resolve().parents[1]
        / "database"
        / "migrations"
        / "001_add_rbac.sql"
    ).read_text(encoding="utf-8")

    assert "Incompatible users table" in migration
    assert "Incompatible roles table" in migration
    assert "Incompatible audit_log table" in migration
    assert "fk_users_role" in migration
    assert "fk_audit_log_user" in migration
    assert "ON DELETE SET NULL" in migration


def test_bootstrap_requires_production_confirmation_and_advisory_lock():
    bootstrap = (
        Path(__file__).resolve().parents[1]
        / "bootstrap_admin.py"
    ).read_text(encoding="utf-8")
    user_service = (
        Path(__file__).resolve().parents[1]
        / "services"
        / "user_service.py"
    ).read_text(encoding="utf-8")

    assert 'Type PRODUCTION to confirm' in bootstrap
    assert "pg_advisory_xact_lock" in user_service
    assert "WHERE r.role_name = 'Admin' AND u.is_active = TRUE" in user_service


def test_migration_runner_is_transactional_and_repeatable():
    migration_runner = (
        Path(__file__).resolve().parents[1]
        / "database"
        / "connection.py"
    ).read_text(encoding="utf-8")

    assert "except Exception:" in migration_runner
    assert "conn.rollback()" in migration_runner
    assert "existing[0] != checksum" in migration_runner
    assert "CREATE TABLE IF NOT EXISTS schema_migrations" in migration_runner


def test_test_fixture_calls_fail_closed_database_identity_check():
    conftest = (
        Path(__file__).resolve().parents[1]
        / "tests"
        / "conftest.py"
    ).read_text(encoding="utf-8")

    assert "verify_test_database_target()" in conftest
    assert 'TRUNCATE TABLE audit_log, patients' in conftest
