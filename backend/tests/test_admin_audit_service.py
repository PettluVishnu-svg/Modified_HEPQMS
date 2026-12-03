from datetime import datetime, timezone
from uuid import uuid4

import pytest

from backend.services import admin_audit_service as audit


pytestmark = pytest.mark.no_db


def test_safe_metadata_allowlists_known_non_secret_fields():
    result = audit._safe_metadata(
        "create_user",
        {"role": "Doctor", "password": "must-not-escape", "token": "secret"},
    )
    assert result == {"role": "Doctor"}


def test_invalid_filters_fail_before_database_access(monkeypatch):
    monkeypatch.setattr(audit, "get_conn", lambda: pytest.fail("database lookup not expected"))
    with pytest.raises(audit.AuditQueryError):
        audit.list_audit_events(uuid4(), limit=101)
    with pytest.raises(audit.AuditQueryError):
        audit.list_audit_events(uuid4(), actor_filter="not-a-uuid")
    with pytest.raises(audit.AuditQueryError):
        audit.list_audit_events(
            uuid4(),
            start_date=datetime.now(timezone.utc),
            end_date=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )


def test_event_serialization_preserves_nullable_target_and_excludes_unknown_metadata():
    event_id = uuid4()
    actor_id = uuid4()
    result = audit._event({
        "id": event_id,
        "actor_id": actor_id,
        "actor_username": "admin",
        "target_id": None,
        "target_username": None,
        "action": "reset_password",
        "occurred_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "metadata": {"password": "secret", "token": "secret"},
    })
    assert result["target"] is None
    assert result["metadata"] == {}
    assert "secret" not in repr(result)
