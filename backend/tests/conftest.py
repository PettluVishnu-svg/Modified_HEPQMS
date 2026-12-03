import uuid

import pytest
import psycopg2

from backend.app import create_app
from backend.config import Config
from backend.database.connection import (
    execute_schema,
    get_test_conn,
    init_test_pool,
    release_test_conn,
    verify_test_database_target,
)
from backend.services import patient_service as svc
from backend.services.auth_service import login_user
from backend.services.user_service import create_user


@pytest.fixture(scope="session")
def db():
    """Initialize only the verified isolated test database for integration tests."""
    if not Config.TEST_SECRET_KEY:
        raise RuntimeError(
            "Database integration tests require TEST_FLASK_SECRET_KEY; "
            "configure a test-only Flask secret before running them."
        )

    verify_test_database_target()
    try:
        init_test_pool()
        execute_schema()
    except psycopg2.OperationalError as exc:
        raise RuntimeError(
            "Database integration tests require a reachable isolated PostgreSQL "
            "database configured by TEST_DB_NAME; no production database was used."
        ) from exc

    yield

    # Cleanup is reached only after the isolated target was verified above.
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS audit_log, patients CASCADE")
        conn.commit()
    finally:
        release_test_conn(conn)


@pytest.fixture(scope="session")
def app(db):
    """Create a test app without initializing a second database pool."""
    return create_app(testing=True, initialize_database=False)


@pytest.fixture(scope="session")
def api_user(db):
    """Create the Doctor identity used by authenticated patient API tests."""
    user = create_user(f"api_{uuid.uuid4().hex[:12]}", "correct-password", "Doctor")
    yield user

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM user_sessions WHERE user_id = %s", (user.id,))
            cur.execute("DELETE FROM users WHERE id = %s", (user.id,))
        conn.commit()
    finally:
        release_test_conn(conn)


@pytest.fixture
def clean_db(db):
    """Reset database-backed state using the verified test database."""
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE audit_log, patients RESTART IDENTITY CASCADE")
        conn.commit()
    finally:
        release_test_conn(conn)
    svc._queue.__init__()

@pytest.fixture
def client(app, api_user):
    raw_token, _session, _user = login_user(api_user.username, "correct-password")
    test_client = app.test_client()
    test_client.set_cookie("heqms_session", raw_token, path="/api")
    return test_client

@pytest.fixture
def make_patient_dict():
    def _make(name="Test Patient", age=35, gender="Male",
              condition="chest pain", priority=4,
              ai_suggested=4, ai_reasoning="Test reason"):
        return {
            "name"                 : name,
            "age"                  : age,
            "gender"               : gender,
            "condition"            : condition,
            "priority"             : priority,
            "ai_suggested_priority": ai_suggested,
            "ai_reasoning"         : ai_reasoning
        }
    return _make
