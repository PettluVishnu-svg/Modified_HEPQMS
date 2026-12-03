import uuid

import pytest

from backend.database.connection import get_test_conn, release_test_conn
from backend.services.auth_service import (
    authenticate_user,
    get_current_user,
    login_user,
    logout_user,
    rotate_session,
)
from backend.services.session_service import hash_session_token
from backend.services.user_service import create_user


pytestmark = pytest.mark.db


@pytest.fixture
def auth_user(db):
    username = f"auth_{uuid.uuid4().hex[:12]}"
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


def test_authentication_and_current_user_resolution(auth_user):
    assert authenticate_user(auth_user.username.upper(), "correct-password").id == auth_user.id
    assert authenticate_user(auth_user.username, "incorrect-password") is None
    assert authenticate_user("missing-auth-user", "correct-password") is None

    raw_token, session, user = login_user(auth_user.username, "correct-password")
    assert user.id == auth_user.id
    assert get_current_user(raw_token).id == auth_user.id

    assert logout_user(raw_token) is True
    assert logout_user(raw_token) is False
    assert get_current_user(raw_token) is None


def test_inactive_user_cannot_authenticate_or_use_session(auth_user):
    raw_token, _, _ = login_user(auth_user.username, "correct-password")

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET is_active = FALSE WHERE id = %s", (auth_user.id,))
        conn.commit()
    finally:
        release_test_conn(conn)

    assert authenticate_user(auth_user.username, "correct-password") is None
    assert login_user(auth_user.username, "correct-password") is None
    assert get_current_user(raw_token) is None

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


def test_session_rotation_revokes_old_token_atomically(auth_user):
    old_token, old_session, _ = login_user(auth_user.username, "correct-password")
    rotated = rotate_session(old_token, auth_user.id, user_agent="rotation-test")

    assert rotated is not None
    new_token, new_session = rotated
    assert new_token != old_token
    assert get_current_user(old_token) is None
    assert get_current_user(new_token).id == auth_user.id
    assert new_session.id != old_session.id
