from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.models.user import User
from backend.models.session import UserSession
from backend.services import auth_service


pytestmark = pytest.mark.no_db


def _user(active=True):
    return User(
        id=uuid4(), username="doctor_one", password_hash=User.hash_password("correct-password"),
        role_id=2, role_name="Doctor", is_active=active,
    )


def test_authenticate_normalizes_username_and_accepts_correct_password(monkeypatch):
    user = _user()
    seen = []
    monkeypatch.setattr(auth_service, "_find_user", lambda clause, params: seen.append(params) or user)

    assert auth_service.authenticate_user("  DOCTOR_ONE  ", "correct-password") is user
    assert seen == [("doctor_one",)]


@pytest.mark.parametrize("username,password", [("unknown", "correct-password"), ("doctor_one", "wrong-password")])
def test_authenticate_rejects_unknown_or_incorrect_credentials(monkeypatch, username, password):
    monkeypatch.setattr(auth_service, "_find_user", lambda *_: None if username == "unknown" else _user())
    assert auth_service.authenticate_user(username, password) is None


def test_authenticate_rejects_inactive_user(monkeypatch):
    monkeypatch.setattr(auth_service, "_find_user", lambda *_: _user(active=False))
    assert auth_service.authenticate_user("doctor_one", "correct-password") is None


def test_authenticate_rejects_invalid_username_without_database_lookup(monkeypatch):
    monkeypatch.setattr(auth_service, "_find_user", lambda *_: pytest.fail("lookup must not occur"))
    assert auth_service.authenticate_user("bad username", "correct-password") is None


def test_login_creates_session_only_after_authentication(monkeypatch):
    user = _user()
    session = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(auth_service, "authenticate_user", lambda *_: user)
    monkeypatch.setattr(auth_service, "create_session", lambda user_id: ("raw-token", session))
    assert auth_service.login_user("doctor_one", "correct-password") == ("raw-token", session, user)


def test_login_result_serialization_excludes_credentials_and_tokens(monkeypatch, caplog):
    user = _user()
    now = datetime.now(timezone.utc)
    session = UserSession(
        id=uuid4(), user_id=user.id, token_hash="a" * 64,
        created_at=now, last_activity_at=now, expires_at=now,
    )
    monkeypatch.setattr(auth_service, "authenticate_user", lambda *_: user)
    monkeypatch.setattr(auth_service, "create_session", lambda user_id: ("raw-token", session))

    raw_token, returned_session, returned_user = auth_service.login_user(
        "doctor_one", "correct-password"
    )

    assert raw_token == "raw-token"
    assert "password_hash" not in returned_user.to_dict()
    assert "token" not in returned_session.to_dict()
    assert "token_hash" not in returned_session.to_dict()
    assert "raw-token" not in caplog.text
    assert "correct-password" not in caplog.text


def test_current_user_rejects_inactive_user_and_revokes_token(monkeypatch):
    session = SimpleNamespace(user_id=uuid4())
    monkeypatch.setattr(auth_service, "get_valid_session", lambda _: session)
    monkeypatch.setattr(auth_service, "_find_user", lambda *_: _user(active=False))
    revoked = []
    monkeypatch.setattr(auth_service, "revoke_session", lambda token: revoked.append(token) or True)
    assert auth_service.get_current_user("raw-token") is None
    assert revoked == ["raw-token"]


def test_logout_is_idempotent_for_missing_token(monkeypatch):
    monkeypatch.setattr(auth_service, "revoke_session", lambda _: pytest.fail("must not revoke"))
    assert auth_service.logout_user(None) is False


def test_password_hashing_enforces_existing_policy():
    with pytest.raises(ValueError, match="at least 12 characters"):
        User.hash_password("too-short")
