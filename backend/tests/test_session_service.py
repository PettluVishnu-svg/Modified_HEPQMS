from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from backend.models.session import UserSession
from backend.services import session_service
from backend.services.session_service import (
    generate_session_token,
    hash_session_token,
)


pytestmark = pytest.mark.no_db


def test_session_token_is_opaque_and_cryptographically_sized():
    token = generate_session_token()

    assert isinstance(token, str)
    assert len(token) >= 40
    assert token != generate_session_token()


def test_session_hash_is_sha256_and_does_not_equal_raw_token():
    token = generate_session_token()
    token_hash = hash_session_token(token)

    assert len(token_hash) == 64
    assert token_hash == hash_session_token(token)
    assert token_hash != token


def test_session_model_safe_serialization_excludes_token_hash():
    now = datetime.now(timezone.utc)
    session = UserSession(
        id=uuid4(),
        user_id=uuid4(),
        token_hash="a" * 64,
        created_at=now,
        last_activity_at=now,
        expires_at=now,
    )

    safe_data = session.to_dict()

    assert "token_hash" not in safe_data
    assert "token" not in safe_data
    assert safe_data["id"] == str(session.id)


def test_hash_rejects_missing_token():
    with pytest.raises(ValueError, match="Session token is required"):
        hash_session_token("")


def test_rotation_rolls_back_when_new_session_insert_fails(monkeypatch):
    now = datetime.now(timezone.utc)
    row = {
        "id": uuid4(), "user_id": uuid4(), "token_hash": hash_session_token("old-token"),
        "created_at": now, "last_activity_at": now, "expires_at": now + timedelta(hours=1),
        "revoked_at": None, "user_agent": None, "ip_address": None, "is_active": True,
    }

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if sql.lstrip().startswith("SELECT"):
                self.result = row
            elif sql.lstrip().startswith("INSERT"):
                raise RuntimeError("simulated session insert failure")

        def fetchone(self):
            return self.result

    class Connection:
        def __init__(self):
            self.rollback_count = 0

        def cursor(self, **kwargs):
            return Cursor()

        def rollback(self):
            self.rollback_count += 1

        def commit(self):
            raise AssertionError("failed rotation must not commit")

    conn = Connection()
    monkeypatch.setattr(session_service, "get_conn", lambda: conn)
    monkeypatch.setattr(session_service, "release_conn", lambda _: None)

    with pytest.raises(RuntimeError, match="simulated session insert failure"):
        session_service.rotate_session("old-token", row["user_id"])

    assert conn.rollback_count == 1


def test_rotation_reuses_original_absolute_expiry(monkeypatch):
    now = datetime.now(timezone.utc)
    original_expiry = now + timedelta(hours=2)
    user_id = uuid4()
    old_row = {
        "id": uuid4(), "user_id": user_id, "token_hash": hash_session_token("old-token"),
        "created_at": now, "last_activity_at": now, "expires_at": original_expiry,
        "revoked_at": None, "user_agent": None, "ip_address": None, "is_active": True,
    }
    new_row = dict(old_row, id=uuid4(), token_hash="b" * 64, created_at=now,
                   last_activity_at=now, expires_at=original_expiry)

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            if sql.lstrip().startswith("SELECT"):
                self.result = old_row

        def fetchone(self):
            return self.result

    class Connection:
        def cursor(self, **kwargs):
            return Cursor()

        def rollback(self):
            raise AssertionError("valid rotation must not roll back")

        def commit(self):
            return None

    inserted = {}
    def insert(cur, inserted_user_id, token_hash, expires_at, user_agent=None, ip_address=None):
        inserted["expires_at"] = expires_at
        return new_row

    monkeypatch.setattr(session_service, "get_conn", lambda: Connection())
    monkeypatch.setattr(session_service, "release_conn", lambda _: None)
    monkeypatch.setattr(session_service, "_insert_session", insert)

    session_service.rotate_session("old-token", user_id)

    assert inserted["expires_at"] == original_expiry


def test_create_session_reads_named_expiry_from_dict_cursor(monkeypatch):
    now = datetime.now(timezone.utc)
    expiry = now + timedelta(hours=8)
    user_id = uuid4()
    created_row = {
        "id": uuid4(), "user_id": user_id, "token_hash": "c" * 64,
        "created_at": now, "last_activity_at": now, "expires_at": expiry,
        "revoked_at": None, "user_agent": None, "ip_address": None,
    }

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=None):
            normalized = " ".join(sql.split())
            if normalized.startswith("SELECT is_active"):
                self.result = {"is_active": True}
            elif "AS expires_at" in normalized:
                self.result = {"expires_at": expiry}
            elif normalized.startswith("INSERT INTO user_sessions"):
                self.result = created_row

        def fetchone(self):
            return self.result

    class Connection:
        def cursor(self, **kwargs):
            return Cursor()

        def commit(self):
            return None

        def rollback(self):
            raise AssertionError("successful creation must not roll back")

    monkeypatch.setattr(session_service, "get_conn", lambda: Connection())
    monkeypatch.setattr(session_service, "release_conn", lambda _: None)
    monkeypatch.setattr(session_service, "generate_session_token", lambda: "raw-token")

    _, created = session_service.create_session(user_id)

    assert created.expires_at == expiry
