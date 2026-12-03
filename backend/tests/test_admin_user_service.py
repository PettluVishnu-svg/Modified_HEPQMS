import pytest

from backend.services import admin_user_service as admin


pytestmark = pytest.mark.no_db


def test_invalid_user_ids_fail_before_database_access(monkeypatch):
    monkeypatch.setattr(admin, "get_conn", lambda: pytest.fail("database lookup not expected"))
    with pytest.raises(admin.UserNotFoundError):
        admin.get_user("not-a-uuid", "not-a-uuid")


def test_password_policy_is_reused_for_admin_password_reset(monkeypatch):
    monkeypatch.setattr(admin, "get_conn", lambda: pytest.fail("database lookup not expected"))
    with pytest.raises(ValueError, match="at least 12 characters"):
        admin.reset_password("00000000-0000-0000-0000-000000000000", "00000000-0000-0000-0000-000000000001", "short")


def test_safe_user_projection_excludes_password_hash():
    row = {
        "id": "00000000-0000-0000-0000-000000000000",
        "username": "admin",
        "role_name": "Admin",
        "is_active": True,
        "created_at": None,
        "updated_at": None,
        "last_login": None,
        "password_hash": "must-not-escape",
    }
    result = admin._safe_user(row)
    assert "password_hash" not in result
    assert "must-not-escape" not in repr(result)


def test_invalid_role_is_rejected_by_existing_role_validation(monkeypatch):
    monkeypatch.setattr(admin, "get_role_id", lambda _: (_ for _ in ()).throw(ValueError("Invalid role")))
    with pytest.raises(ValueError, match="Invalid role"):
        admin.create_user("00000000-0000-0000-0000-000000000000", "staff_user", "long-secure-password", "Unknown")
