from uuid import uuid4

import pytest
from flask import Flask

from backend.models.user import User
from backend.routes import admin_routes
from backend.routes.admin_routes import admin_bp
from backend.services import auth_service


pytestmark = pytest.mark.no_db


@pytest.fixture
def route_client(monkeypatch):
    app = Flask(__name__)
    app.secret_key = "test-only-audit-route-secret"
    app.config["AUTH_COOKIE_NAME"] = "heqms_session"
    app.register_blueprint(admin_bp, url_prefix="/api")
    user = User(
        id=uuid4(), username="admin", password_hash="unused", role_id=1,
        role_name="Admin", is_active=True,
    )
    monkeypatch.setattr(auth_service, "get_current_user", lambda token: user if token else None)
    monkeypatch.setattr(
        admin_routes,
        "list_audit_events",
        lambda actor_id, **kwargs: {"items": [], "limit": kwargs["limit"], "offset": kwargs["offset"], "total": 0},
    )
    client = app.test_client()
    client.set_cookie("heqms_session", "synthetic-token", path="/api")
    return client


def test_unauthenticated_audit_request_returns_401(route_client):
    route_client.delete_cookie("heqms_session", path="/api")
    response = route_client.get("/api/admin/audit-events")
    assert response.status_code == 401
    assert response.get_json() == {"error": "Authentication required"}


def test_admin_can_read_audit_events(route_client):
    response = route_client.get("/api/admin/audit-events?limit=10&offset=2")
    assert response.status_code == 200
    assert response.get_json() == {"items": [], "limit": 10, "offset": 2, "total": 0}


@pytest.mark.parametrize("role", ["Doctor", "Triage Staff", "Receptionist"])
def test_non_admin_roles_receive_403(route_client, monkeypatch, role):
    user = User(
        id=uuid4(), username="staff", password_hash="unused", role_id=1,
        role_name=role, is_active=True,
    )
    monkeypatch.setattr(auth_service, "get_current_user", lambda token: user)
    response = route_client.get("/api/admin/audit-events")
    assert response.status_code == 403


@pytest.mark.parametrize("query", [
    "?limit=101",
    "?offset=-1",
    "?actor_user_id=bad",
    "?start_date=bad-date",
])
def test_invalid_audit_query_returns_400(route_client, query, monkeypatch):
    response = route_client.get("/api/admin/audit-events" + query)
    assert response.status_code == 400
