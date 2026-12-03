from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app import create_app
from backend.config import Config
from backend.models.user import User
from backend.routes import patient_routes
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
