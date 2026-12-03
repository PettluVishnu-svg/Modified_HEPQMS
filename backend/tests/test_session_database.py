import pytest
from psycopg2.extras import RealDictCursor
from uuid import uuid4

from backend.database.connection import get_test_conn, release_test_conn
from backend.services.session_service import (
    create_session,
    get_valid_session,
    hash_session_token,
    revoke_session,
)


pytestmark = pytest.mark.db


@pytest.fixture
def session_user(db):
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM roles WHERE role_name = 'Doctor'")
            role_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO users (username, password_hash, role_id, is_active)
                VALUES ('session_test_user', %s, %s, TRUE)
                RETURNING id
                """,
                ("scrypt-test-placeholder", role_id),
            )
            user_id = cur.fetchone()[0]
        conn.commit()
    finally:
        release_test_conn(conn)

    yield user_id

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM user_sessions WHERE user_id = %s", (user_id,))
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
    finally:
        release_test_conn(conn)


def test_session_stores_hash_and_supports_lookup_and_revoke(session_user):
    raw_token, created = create_session(
        session_user,
        user_agent="pytest",
        ip_address="127.0.0.1",
    )

    assert created.user_id == session_user
    assert created.token_hash == hash_session_token(raw_token)

    conn = get_test_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT token_hash FROM user_sessions WHERE id = %s",
                (created.id,),
            )
            row = cur.fetchone()
        assert row["token_hash"] == hash_session_token(raw_token)
        assert row["token_hash"] != raw_token
    finally:
        release_test_conn(conn)

    active = get_valid_session(raw_token)
    assert active is not None
    assert active.id == created.id

    assert revoke_session(raw_token) is True
    assert get_valid_session(raw_token) is None


def test_idle_expiry_revokes_session(session_user):
    raw_token, created = create_session(session_user)

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_sessions
                SET last_activity_at = NOW() - INTERVAL '31 minutes'
                WHERE id = %s
                """,
                (created.id,),
            )
        conn.commit()
    finally:
        release_test_conn(conn)

    assert get_valid_session(raw_token) is None


def test_absolute_expiry_rejects_session(session_user):
    raw_token, created = create_session(session_user)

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
                (created.id,),
            )
            cur.execute(
                """
                SELECT expires_at < NOW(),
                       last_activity_at > NOW() - INTERVAL '30 minutes'
                FROM user_sessions
                WHERE id = %s
                """,
                (created.id,),
            )
            is_absolutely_expired, is_idle_active = cur.fetchone()
        conn.commit()
    finally:
        release_test_conn(conn)

    assert is_absolutely_expired is True
    assert is_idle_active is True
    assert get_valid_session(raw_token) is None


def test_direct_session_creation_rejects_inactive_and_nonexistent_users(session_user):
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET is_active = FALSE WHERE id = %s", (session_user,))
        conn.commit()
    finally:
        release_test_conn(conn)

    with pytest.raises(ValueError, match="inactive or nonexistent"):
        create_session(session_user)

    with pytest.raises(ValueError, match="inactive or nonexistent"):
        create_session(uuid4())
