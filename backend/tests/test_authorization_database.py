import uuid

import pytest

from backend.app import create_app
from backend.database.connection import get_test_conn, release_test_conn
from backend.security.authorization import require_authenticated
from backend.services.auth_service import login_user
from backend.services.session_service import hash_session_token, revoke_session
from backend.services.user_service import create_user


pytestmark = pytest.mark.db


@pytest.fixture
def authorization_user(db):
    username = f"authz_{uuid.uuid4().hex[:12]}"
    user = create_user(username, "correct-password", "Doctor")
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
def authorization_app(db):
    app = create_app(testing=True, initialize_database=False)
    _register_protected_route(app, "revoked-session")
    _register_protected_route(app, "expired-session")
    return app


def _register_protected_route(app, endpoint):
    @require_authenticated
    def protected():
        return {"authenticated": True}

    app.add_url_rule(
        "/api/test/authorization/" + endpoint,
        endpoint="test_authorization_" + endpoint,
        view_func=protected,
    )


def test_revoked_real_session_is_rejected_by_decorator(authorization_app, authorization_user):
    endpoint = "revoked-session"
    raw_token, _session, _user = login_user(authorization_user.username, "correct-password")
    first_client = authorization_app.test_client()
    first_client.set_cookie("heqms_session", raw_token, path="/api")

    first_response = first_client.get("/api/test/authorization/" + endpoint)
    assert first_response.status_code == 200

    assert revoke_session(raw_token) is True

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT revoked_at IS NOT NULL FROM user_sessions WHERE token_hash = %s",
                (hash_session_token(raw_token),),
            )
            assert cur.fetchone()[0] is True
    finally:
        release_test_conn(conn)

    second_client = authorization_app.test_client()
    second_client.set_cookie("heqms_session", raw_token, path="/api")
    second_response = second_client.get("/api/test/authorization/" + endpoint)
    assert second_response.status_code == 401
    assert second_response.get_json() == {"error": "Authentication required"}


def test_expired_real_session_is_rejected_by_decorator(authorization_app, authorization_user):
    endpoint = "expired-session"
    raw_token, session, _user = login_user(authorization_user.username, "correct-password")

    from backend.database.connection import get_test_conn, release_test_conn
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_sessions
                SET created_at = NOW() - INTERVAL '8 hours' - INTERVAL '1 second',
                    last_activity_at = NOW() - INTERVAL '1 second',
                    expires_at = NOW() - INTERVAL '1 second'
                WHERE id = %s
                """,
                (session.id,),
            )
        conn.commit()
    finally:
        release_test_conn(conn)

    client = authorization_app.test_client()
    client.set_cookie("heqms_session", raw_token, path="/api")
    response = client.get("/api/test/authorization/" + endpoint)
    assert response.status_code == 401
    assert response.get_json() == {"error": "Authentication required"}
