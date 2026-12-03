from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app import create_app
from backend.config import Config
from backend.models.user import User
from backend.routes import patient_routes
from backend.routes import admin_routes
from backend.security.permissions import (
    ADMIT_PATIENT,
    REGISTER_PATIENT,
    REMOVE_PATIENT,
    REQUEST_PRIORITY_SUGGESTION,
    UPDATE_PRIORITY,
    VIEW_HISTORY,
    VIEW_QUEUE,
    VIEW_STATISTICS,
)


pytestmark = pytest.mark.no_db


ENDPOINTS = {
    "suggest": ("POST", "/api/suggest-priority", REQUEST_PRIORITY_SUGGESTION),
    "register": ("POST", "/api/patients", REGISTER_PATIENT),
    "queue": ("GET", "/api/patients", VIEW_QUEUE),
    "admit": ("POST", "/api/patients/admit-next", ADMIT_PATIENT),
    "priority": ("PUT", "/api/patients/patient-id/priority", UPDATE_PRIORITY),
    "remove": ("DELETE", "/api/patients/patient-id", REMOVE_PATIENT),
    "stats": ("GET", "/api/stats", VIEW_STATISTICS),
    "history": ("GET", "/api/history", VIEW_HISTORY),
}

MUTATION_ENDPOINTS = [
    ("POST", "/api/suggest-priority"),
    ("POST", "/api/patients"),
    ("POST", "/api/patients/admit-next"),
    ("PUT", "/api/patients/patient-id/priority"),
    ("DELETE", "/api/patients/patient-id"),
]

ROLE_CAPABILITIES = {
    "Admin": set(),
    "Doctor": {capability for _, _, capability in ENDPOINTS.values()},
    "Triage Staff": {VIEW_QUEUE, VIEW_STATISTICS, VIEW_HISTORY},
    "Receptionist": {REGISTER_PATIENT},
}


def _user(role):
    return User(uuid4(), "test-user", "unused", 1, role, True)


@pytest.fixture
def patient_client(monkeypatch):
    monkeypatch.setattr(Config, "TEST_SECRET_KEY", "authorization-route-test-secret")
    app = create_app(testing=True, initialize_database=False)
    patient = SimpleNamespace(to_dict=lambda: {"id": "patient-id"}, id="patient-id", priority=3)
    monkeypatch.setattr(patient_routes.svc, "register_patient", lambda **_: patient)
    monkeypatch.setattr(patient_routes.svc, "get_waiting_queue", lambda: [])
    monkeypatch.setattr(patient_routes.svc, "admit_next_patient", lambda: patient)
    monkeypatch.setattr(patient_routes.svc, "update_priority", lambda *_: True)
    monkeypatch.setattr(patient_routes.svc, "remove_patient", lambda *_: True)
    monkeypatch.setattr(patient_routes.svc, "get_stats", lambda: {"total": 0})
    monkeypatch.setattr(patient_routes.svc, "get_history", lambda: [])
    monkeypatch.setattr(patient_routes.svc._queue, "size", lambda: 0)
    monkeypatch.setattr(patient_routes, "suggest_priority", lambda *_: {"priority": 3})
    return app.test_client(), app


def _request(client, method, path):
    kwargs = {"headers": {"Cookie": "heqms_session=synthetic-token"}}
    if method in {"POST", "PUT", "DELETE"}:
        csrf = client.get("/api/auth/csrf").get_json()["csrf_token"]
        kwargs["headers"]["X-CSRF-Token"] = csrf
    if method in {"POST", "PUT"}:
        kwargs["json"] = {
            "name": "Patient",
            "age": 35,
            "gender": "Other",
            "condition": "test",
            "priority": 3,
            "new_priority": 3,
        }
    return client.open(path, method=method, **kwargs)


@pytest.mark.parametrize("role", ROLE_CAPABILITIES)
@pytest.mark.parametrize("method,path,capability", ENDPOINTS.values())
def test_patient_endpoints_follow_approved_role_matrix(
    monkeypatch, patient_client, role, method, path, capability
):
    client, _app = patient_client
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: _user(role),
    )

    response = _request(client, method, path)
    expected_status = (
        201 if capability in ROLE_CAPABILITIES[role] and method == "POST" and path == "/api/patients" else
        200 if capability in ROLE_CAPABILITIES[role] else
        403
    )
    assert response.status_code == expected_status


def test_unauthenticated_patient_endpoint_returns_401(monkeypatch, patient_client):
    client, _app = patient_client
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: None,
    )
    response = client.get("/api/patients")
    assert response.status_code == 401
    assert response.get_json() == {"error": "Authentication required"}


def test_authentication_and_permission_checks_precede_csrf(monkeypatch, patient_client):
    client, _app = patient_client
    client.delete_cookie("heqms_session", path="/api")
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: None,
    )
    response = client.post("/api/patients", json={})
    assert response.status_code == 401

    client.set_cookie("heqms_session", "synthetic-token", path="/api")
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: _user("Triage Staff"),
    )
    response = client.post("/api/patients", json={})
    assert response.status_code == 403
    assert response.get_json() == {"error": "Forbidden"}


def test_all_patients_endpoint_is_unavailable_without_service_call(monkeypatch, patient_client):
    client, _app = patient_client
    monkeypatch.setattr(
        patient_routes.svc,
        "get_all_patients_db",
        lambda: pytest.fail("all-patients service must not be called"),
    )
    response = client.get("/api/patients/all")
    assert response.status_code == 404
    assert response.get_json() == {"error": "Endpoint not found"}


def test_health_is_basic_liveness_and_does_not_call_services(monkeypatch, patient_client):
    client, _app = patient_client
    monkeypatch.setattr(
        patient_routes.svc,
        "get_stats",
        lambda: pytest.fail("health must not call patient services"),
    )
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


@pytest.mark.parametrize("method,path", MUTATION_ENDPOINTS)
@pytest.mark.parametrize("token_kind", ["missing", "malformed", "invalid", "expired"])
def test_patient_mutations_reject_invalid_csrf_without_calling_services(
    monkeypatch, patient_client, method, path, token_kind
):
    client, app = patient_client
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: _user("Doctor"),
    )
    service_target = {
        "/api/suggest-priority": (patient_routes, "suggest_priority"),
        "/api/patients": (patient_routes.svc, "register_patient"),
        "/api/patients/admit-next": (patient_routes.svc, "admit_next_patient"),
        "/api/patients/patient-id/priority": (patient_routes.svc, "update_priority"),
        "/api/patients/patient-id": (patient_routes.svc, "remove_patient"),
    }
    target_module, target_name = service_target[path]
    monkeypatch.setattr(
        target_module,
        target_name,
        lambda *args, **kwargs: pytest.fail("patient service must not be called"),
    )
    headers = {"Cookie": "heqms_session=synthetic-token"}
    if token_kind == "malformed":
        headers["X-CSRF-Token"] = "not-a-token"
    elif token_kind == "invalid":
        headers["X-CSRF-Token"] = "eyJub25jZSI6ImZha2UifQ.invalid.signature"
    elif token_kind == "expired":
        csrf = client.get("/api/auth/csrf").get_json()["csrf_token"]
        app.config["AUTH_CSRF_MAX_AGE"] = -1
        headers["X-CSRF-Token"] = csrf

    response = client.open(path, method=method, headers=headers)
    assert response.status_code == 403
    assert response.get_json() == {"error": "CSRF validation failed"}


def test_api_responses_are_not_cached_and_frontend_is_not_affected(monkeypatch, patient_client):
    client, _app = patient_client
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: _user("Doctor"),
    )
    assert client.get("/api/health").headers["Cache-Control"] == "no-store"
    assert client.get("/api/patients").headers["Cache-Control"] == "no-store"
    assert client.get("/api/stats").headers["Cache-Control"] == "no-store"
    assert client.get("/api/history").headers["Cache-Control"] == "no-store"
    csrf = client.get("/api/auth/csrf").get_json()["csrf_token"]
    assert client.post(
        "/api/suggest-priority",
        json={"name": "Patient", "age": 35, "condition": "test"},
        headers={"X-CSRF-Token": csrf},
    ).headers["Cache-Control"] == "no-store"
    assert client.get("/api/not-found").headers["Cache-Control"] == "no-store"
    assert client.get("/").headers.get("Cache-Control") != "no-store"
    assert client.get("/static/css/style.css").headers.get("Cache-Control") != "no-store"


def test_admin_api_responses_are_not_cached(patient_client, monkeypatch):
    client, _app = patient_client
    admin = _user("Admin")
    monkeypatch.setattr(
        "backend.security.authorization.auth_service.get_current_user",
        lambda _: admin,
    )
    monkeypatch.setattr(admin_routes.admin_user_service, "list_users", lambda _: [])
    monkeypatch.setattr(admin_routes.admin_user_service, "get_user", lambda *_args: {"id": "admin"})
    monkeypatch.setattr(
        admin_routes,
        "list_audit_events",
        lambda *_args, **_kwargs: {"items": [], "limit": 50, "offset": 0, "total": 0},
    )
    monkeypatch.setattr(admin_routes.admin_user_service, "create_user", lambda *_args: {"id": "new"})

    assert client.get("/api/admin/users").headers["Cache-Control"] == "no-store"
    assert client.get("/api/admin/users/admin-id").headers["Cache-Control"] == "no-store"
    assert client.get("/api/admin/audit-events").headers["Cache-Control"] == "no-store"
    csrf = client.get("/api/auth/csrf").get_json()["csrf_token"]
    response = client.post(
        "/api/admin/users",
        json={"username": "new", "password": "long-password", "role": "Doctor"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
