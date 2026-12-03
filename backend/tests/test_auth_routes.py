from datetime import datetime, timezone
from uuid import uuid4

import pytest

from backend.app import create_app
from backend.config import Config
from backend.models.session import UserSession
from backend.models.user import User
from backend.routes import auth_routes


pytestmark = pytest.mark.no_db


@pytest.fixture
def auth_client(monkeypatch):
    monkeypatch.setattr(Config, "TEST_SECRET_KEY", "stage3-route-test-secret")
    app = create_app(testing=True, initialize_database=False)
    return app.test_client()


def _user():
    return User(
        id=uuid4(), username="doctor_one", password_hash="not-returned",
        role_id=2, role_name="Doctor", is_active=True,
    )


def _csrf(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()["csrf_token"]


def test_login_sets_secure_cookie_attributes_and_safe_json(monkeypatch, auth_client):
    user = _user()
    now = datetime.now(timezone.utc)
    session = UserSession(uuid4(), user.id, "a" * 64, now, now, now)
    monkeypatch.setattr(auth_routes, "login_user", lambda username, password: ("raw-token", session, user))

    response = auth_client.post(
        "/api/auth/login",
        json={"username": "doctor_one", "password": "correct-password"},
        headers={"X-CSRF-Token": _csrf(auth_client)},
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body == {"user": user.to_dict()}
    assert "raw-token" not in response.get_data(as_text=True)
    assert "password_hash" not in response.get_data(as_text=True)
    cookie = response.headers["Set-Cookie"]
    assert "heqms_session=raw-token" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Path=/api" in cookie
    assert "Secure" not in cookie
    assert response.headers["Cache-Control"] == "no-store"


def test_login_rejects_bad_credentials_with_generic_401(monkeypatch, auth_client):
    monkeypatch.setattr(auth_routes, "login_user", lambda *_: None)
    response = auth_client.post(
        "/api/auth/login",
        json={"username": "unknown", "password": "wrong"},
        headers={"X-CSRF-Token": _csrf(auth_client)},
    )
    assert response.status_code == 401
    assert response.get_json() == {"error": "Invalid username or password"}


@pytest.mark.parametrize("body", [{}, {"username": "only"}, {"password": "only"}])
def test_login_rejects_missing_fields(auth_client, body):
    response = auth_client.post(
        "/api/auth/login", json=body, headers={"X-CSRF-Token": _csrf(auth_client)}
    )
    assert response.status_code == 400


def test_login_rejects_non_json_body(auth_client):
    response = auth_client.post(
        "/api/auth/login", data="not-json", headers={"X-CSRF-Token": _csrf(auth_client)}
    )
    assert response.status_code == 400


def test_current_user_returns_safe_user_or_401(monkeypatch, auth_client):
    user = _user()
    monkeypatch.setattr(auth_routes, "get_current_user", lambda token: user if token == "raw-token" else None)
    auth_client.set_cookie("heqms_session", "raw-token", path="/api")
    response = auth_client.get("/api/auth/me")
    assert response.status_code == 200
    assert response.get_json() == {"user": user.to_dict()}
    assert response.headers["Cache-Control"] == "no-store"
    auth_client.delete_cookie("heqms_session", path="/api")
    missing_response = auth_client.get("/api/auth/me")
    assert missing_response.status_code == 401
    assert missing_response.headers["Cache-Control"] == "no-store"


def test_logout_is_idempotent_and_clears_cookie(monkeypatch, auth_client):
    revoked = []
    monkeypatch.setattr(auth_routes, "logout_user", lambda token: revoked.append(token) or False)
    csrf = _csrf(auth_client)
    response = auth_client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert revoked == [None]
    cookie = response.headers["Set-Cookie"]
    assert "heqms_session=" in cookie
    assert "Path=/api" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Max-Age=0" in cookie
    assert "Secure" not in cookie
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("header", [None, "invalid-token"])
def test_login_rejects_missing_or_invalid_csrf(auth_client, header):
    headers = {} if header is None else {"X-CSRF-Token": header}
    response = auth_client.post(
        "/api/auth/login", json={"username": "u", "password": "p"}, headers=headers
    )
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"


def test_login_rejects_expired_csrf(monkeypatch, auth_client):
    csrf = _csrf(auth_client)
    monkeypatch.setitem(auth_client.application.config, "AUTH_CSRF_MAX_AGE", -1)
    response = auth_client.post(
        "/api/auth/login",
        json={"username": "u", "password": "p"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"


def test_logout_rejects_expired_csrf(monkeypatch, auth_client):
    csrf = _csrf(auth_client)
    monkeypatch.setitem(auth_client.application.config, "AUTH_CSRF_MAX_AGE", -1)
    response = auth_client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"


def test_csrf_token_is_accepted(monkeypatch, auth_client):
    monkeypatch.setattr(auth_routes, "logout_user", lambda _: False)
    response = auth_client.post(
        "/api/auth/logout", headers={"X-CSRF-Token": _csrf(auth_client)}
    )
    assert response.status_code == 200


def test_production_cookie_can_be_secure_while_testing_cookie_is_not(monkeypatch):
    monkeypatch.setattr(Config, "SECRET_KEY", "stage3-production-test-secret")
    monkeypatch.setattr(Config, "TEST_SECRET_KEY", "stage3-test-secret")
    monkeypatch.setattr(Config, "AUTH_COOKIE_SECURE", True)
    production_app = create_app(testing=False, initialize_database=False)
    testing_app = create_app(testing=True, initialize_database=False)
    assert production_app.config["AUTH_COOKIE_SECURE"] is True
    assert testing_app.config["AUTH_COOKIE_SECURE"] is False


def test_non_testing_app_fails_closed_when_cookie_security_is_disabled(monkeypatch):
    monkeypatch.setattr(Config, "SECRET_KEY", "stage3-production-test-secret")
    monkeypatch.setattr(Config, "AUTH_COOKIE_SECURE", False)
    with pytest.raises(RuntimeError, match="AUTH_COOKIE_SECURE must be true"):
        create_app(testing=False, initialize_database=False)
