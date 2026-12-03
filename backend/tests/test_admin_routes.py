from uuid import uuid4

import pytest
from flask import Flask

from backend.models.user import User
from backend.routes import admin_routes
from backend.routes.admin_routes import admin_bp
from backend.routes.auth_routes import auth_bp
from backend.services import auth_service


pytestmark = pytest.mark.no_db


USER_ID = uuid4()


def _safe_user(role="Doctor"):
    return {
        "id": str(USER_ID),
        "username": "staff_one",
        "role": role,
        "is_active": True,
        "created_at": None,
        "updated_at": None,
        "last_login": None,
    }


@pytest.fixture
def admin_client(monkeypatch):
    app = Flask(__name__)
    app.secret_key = "admin-route-test-secret"
    app.config.update(
        AUTH_COOKIE_NAME="heqms_session",
        AUTH_CSRF_MAX_AGE=1800,
    )
    app.register_blueprint(auth_bp, url_prefix="/api")
    app.register_blueprint(admin_bp, url_prefix="/api")
    admin = User(USER_ID, "admin", "unused", 1, "Admin", True)
    monkeypatch.setattr(auth_service, "get_current_user", lambda token: admin if token else None)
    monkeypatch.setattr(admin_routes.admin_user_service, "list_users", lambda actor: [_safe_user()])
    monkeypatch.setattr(admin_routes.admin_user_service, "get_user", lambda actor, user_id: _safe_user())
    monkeypatch.setattr(admin_routes.admin_user_service, "create_user", lambda *args: _safe_user())
    monkeypatch.setattr(admin_routes.admin_user_service, "update_user_details", lambda *args: _safe_user())
    monkeypatch.setattr(admin_routes.admin_user_service, "set_user_active", lambda *args: _safe_user())
    monkeypatch.setattr(admin_routes.admin_user_service, "assign_role", lambda *args: _safe_user("Triage Staff"))
    monkeypatch.setattr(admin_routes.admin_user_service, "reset_password", lambda *args: True)
    client = app.test_client()
    client.set_cookie("heqms_session", "synthetic-token", path="/api")
    return client


def _csrf(client):
    return client.get("/api/auth/csrf").get_json()["csrf_token"]


def test_admin_can_list_and_get_users(admin_client):
    response = admin_client.get("/api/admin/users")
    assert response.status_code == 200
    assert response.get_json()["users"][0]["role"] == "Doctor"

    response = admin_client.get(f"/api/admin/users/{USER_ID}")
    assert response.status_code == 200
    assert response.get_json()["id"] == str(USER_ID)


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/admin/users", {"username": "new", "password": "long-password", "role": "Doctor"}),
    ("patch", f"/api/admin/users/{USER_ID}", {"username": "renamed"}),
    ("patch", f"/api/admin/users/{USER_ID}/status", {"is_active": False}),
    ("patch", f"/api/admin/users/{USER_ID}/role", {"role": "Doctor"}),
    ("post", f"/api/admin/users/{USER_ID}/password", {"password": "long-password"}),
])
def test_mutations_require_csrf(admin_client, method, path, body):
    response = getattr(admin_client, method)(path, json=body)
    assert response.status_code == 403
    response = getattr(admin_client, method)(path, json=body, headers={"X-CSRF-Token": "bad"})
    assert response.status_code == 403


def test_admin_mutations_delegate_and_return_expected_statuses(admin_client):
    csrf = _csrf(admin_client)
    headers = {"X-CSRF-Token": csrf}

    assert admin_client.post(
        "/api/admin/users", json={"username": "new", "password": "long-password", "role": "Doctor"}, headers=headers
    ).status_code == 201
    assert admin_client.patch(
        f"/api/admin/users/{USER_ID}", json={"username": "renamed"}, headers=headers
    ).status_code == 200
    assert admin_client.patch(
        f"/api/admin/users/{USER_ID}/status", json={"is_active": False}, headers=headers
    ).status_code == 200
    assert admin_client.patch(
        f"/api/admin/users/{USER_ID}/role", json={"role": "Doctor"}, headers=headers
    ).status_code == 200
    response = admin_client.post(
        f"/api/admin/users/{USER_ID}/password", json={"password": "long-password"}, headers=headers
    )
    assert response.status_code == 204
    assert response.get_data() == b""


@pytest.mark.parametrize("body", [
    {"is_active": "false"},
    {"is_active": 0},
    {"wrong": True},
])
def test_invalid_mutation_input_returns_400(admin_client, body):
    response = admin_client.patch(
        f"/api/admin/users/{USER_ID}/status",
        json=body,
        headers={"X-CSRF-Token": _csrf(admin_client)},
    )
    assert response.status_code == 400


def test_invalid_path_uuid_returns_400(admin_client):
    response = admin_client.get("/api/admin/users/not-a-uuid")
    assert response.status_code == 400


@pytest.mark.parametrize("role", ["Doctor", "Triage Staff", "Receptionist"])
def test_non_admin_roles_receive_403(admin_client, monkeypatch, role):
    user = User(USER_ID, "staff", "unused", 2, role, True)
    monkeypatch.setattr(auth_service, "get_current_user", lambda token: user)
    assert admin_client.get("/api/admin/users").status_code == 403


def test_missing_session_returns_401(admin_client):
    admin_client.delete_cookie("heqms_session", path="/api")
    response = admin_client.get("/api/admin/users")
    assert response.status_code == 401
