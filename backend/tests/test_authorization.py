from datetime import datetime, timezone
from uuid import uuid4

import pytest
from flask import Flask, g

from backend.models.user import User
from backend.security.authorization import require_authenticated, require_permission
from backend.security.permissions import (
    ADMIT_PATIENT,
    ALL_CAPABILITIES,
    MANAGE_ROLES,
    MANAGE_USERS,
    REGISTER_PATIENT,
    REMOVE_PATIENT,
    REQUEST_PRIORITY_SUGGESTION,
    UPDATE_PRIORITY,
    VIEW_AUDIT_LOGS,
    VIEW_HISTORY,
    VIEW_QUEUE,
    VIEW_STATISTICS,
    ROLE_CAPABILITIES,
)

pytestmark = pytest.mark.no_db


def _app(monkeypatch, user=None, token="raw-token"):
    app = Flask(__name__)
    app.config["AUTH_COOKIE_NAME"] = "heqms_session"

    def resolve(raw_token):
        return user

    monkeypatch.setattr("backend.security.authorization.auth_service.get_current_user", resolve)
    return app


def _user(role_name, active=True):
    return User(
        id=uuid4(), username="test_user", password_hash="not-used",
        role_id=1, role_name=role_name, is_active=active,
        created_at=datetime.now(timezone.utc),
    )


def _register(app, decorator):
    @app.get("/protected")
    @decorator
    def protected():
        return {"ok": True, "user_id": str(g.current_user.id)}


def test_approved_role_mapping_is_exact():
    expected = {
        "Admin": frozenset({MANAGE_USERS, MANAGE_ROLES, VIEW_AUDIT_LOGS}),
        "Doctor": frozenset({
            VIEW_QUEUE,
            VIEW_STATISTICS,
            VIEW_HISTORY,
            REGISTER_PATIENT,
            REQUEST_PRIORITY_SUGGESTION,
            UPDATE_PRIORITY,
            ADMIT_PATIENT,
            REMOVE_PATIENT,
        }),
        "Triage Staff": frozenset({VIEW_QUEUE, VIEW_STATISTICS, VIEW_HISTORY}),
        "Receptionist": frozenset({REGISTER_PATIENT}),
    }

    assert ROLE_CAPABILITIES == expected
    assert ALL_CAPABILITIES == frozenset().union(*expected.values())


@pytest.mark.parametrize("role,capability", [
    ("Admin", MANAGE_USERS), ("Admin", MANAGE_ROLES), ("Admin", VIEW_AUDIT_LOGS),
    ("Doctor", VIEW_QUEUE), ("Doctor", VIEW_STATISTICS), ("Doctor", VIEW_HISTORY),
    ("Doctor", REGISTER_PATIENT), ("Doctor", REQUEST_PRIORITY_SUGGESTION),
    ("Doctor", UPDATE_PRIORITY), ("Doctor", ADMIT_PATIENT), ("Doctor", REMOVE_PATIENT),
    ("Triage Staff", VIEW_QUEUE), ("Triage Staff", VIEW_STATISTICS),
    ("Triage Staff", VIEW_HISTORY), ("Receptionist", REGISTER_PATIENT),
])
def test_authorized_role_can_access_capability(monkeypatch, role, capability):
    app = _app(monkeypatch, _user(role))
    _register(app, require_permission(capability))
    response = app.test_client().get("/protected", headers={"Cookie": "heqms_session=raw-token"})
    assert response.status_code == 200


def test_unknown_role_is_denied(monkeypatch):
    app = _app(monkeypatch, _user("Unknown"))
    _register(app, require_permission(VIEW_QUEUE))
    response = app.test_client().get("/protected")
    assert response.status_code == 403
    assert response.get_json() == {"error": "Forbidden"}


def test_unknown_capability_is_denied(monkeypatch):
    app = _app(monkeypatch, _user("Doctor"))
    _register(app, require_permission("unknown_capability"))
    response = app.test_client().get("/protected")
    assert response.status_code == 403
    assert response.get_json() == {"error": "Forbidden"}


@pytest.mark.parametrize("token", [None, "invalid", "expired", "revoked"])
def test_missing_or_invalid_session_returns_401(monkeypatch, token):
    app = _app(monkeypatch, None)
    _register(app, require_authenticated)
    response = app.test_client().get(
        "/protected",
        headers={} if token is None else {"Cookie": f"heqms_session={token}"},
    )
    assert response.status_code == 401
    assert response.get_json() == {"error": "Authentication required"}


def test_inactive_user_is_denied(monkeypatch):
    app = _app(monkeypatch, _user("Doctor", active=False))
    _register(app, require_authenticated)
    response = app.test_client().get("/protected")
    assert response.status_code == 401


def test_authenticated_user_is_stored_on_flask_g(monkeypatch):
    user = _user("Doctor")
    app = _app(monkeypatch, user)
    _register(app, require_authenticated)
    with app.test_request_context("/"):
        response = app.view_functions["protected"]()
        assert response["ok"] is True
        assert g.current_user is user


def test_permission_check_reuses_request_user(monkeypatch):
    user = _user("Doctor")
    app = _app(monkeypatch, user)
    calls = []
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda token: calls.append(token) or user,
    )
    _register(app, require_permission(VIEW_QUEUE))
    with app.test_request_context("/"):
        app.view_functions["protected"]()
        app.view_functions["protected"]()
    assert len(calls) == 1


def test_forbidden_response_does_not_contain_raw_token(monkeypatch):
    raw_token = "secret-session-token"
    app = _app(monkeypatch, _user("Receptionist"), token=raw_token)
    _register(app, require_permission(VIEW_QUEUE))
    response = app.test_client().get("/protected", headers={"Cookie": f"heqms_session={raw_token}"})
    assert response.status_code == 403
    assert raw_token not in response.get_data(as_text=True)


@pytest.mark.parametrize("user,status", [
    (_user("Doctor"), 200),
    (None, 401),
    (_user("Receptionist"), 403),
])
def test_raw_token_is_absent_from_protected_responses_and_headers(monkeypatch, user, status):
    raw_token = "synthetic-session-token"
    app = _app(monkeypatch, user, token=raw_token)
    _register(app, require_permission(VIEW_QUEUE))

    response = app.test_client().get(
        "/protected",
        headers={"Cookie": f"heqms_session={raw_token}"},
    )

    assert response.status_code == status
    assert raw_token not in response.get_data(as_text=True)
    assert all(raw_token not in value for value in response.headers.values())


def test_raw_token_is_not_logged_by_authorization(caplog, monkeypatch):
    raw_token = "synthetic-session-token"
    app = _app(monkeypatch, _user("Receptionist"), token=raw_token)
    _register(app, require_permission(VIEW_QUEUE))

    with caplog.at_level("DEBUG"):
        response = app.test_client().get(
            "/protected",
            headers={"Cookie": f"heqms_session={raw_token}"},
        )

    assert response.status_code == 403
    assert raw_token not in caplog.text

