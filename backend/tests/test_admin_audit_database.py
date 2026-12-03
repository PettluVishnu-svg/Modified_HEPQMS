import uuid

import pytest

from backend.database.connection import get_test_conn, release_test_conn
from backend.services.admin_audit_service import list_audit_events
from backend.services.user_service import create_user


pytestmark = pytest.mark.db


@pytest.fixture
def audit_users(db):
    suffix = uuid.uuid4().hex[:12]
    admin = create_user(
        f"audit_admin_{suffix}", "audit-admin-password", "Admin"
    )
    target = create_user(
        f"audit_target_{suffix}", "audit-target-password", "Doctor"
    )
    yield admin, target
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            ids = [str(admin.id), str(target.id)]
            cur.execute(
                "DELETE FROM admin_audit_events "
                "WHERE actor_user_id = ANY(%s::uuid[]) OR target_user_id = ANY(%s::uuid[])",
                (ids, ids),
            )
            cur.execute("DELETE FROM user_sessions WHERE user_id = ANY(%s::uuid[])", (ids,))
            cur.execute("DELETE FROM users WHERE id = ANY(%s::uuid[])", (ids,))
        conn.commit()
    finally:
        release_test_conn(conn)


def test_admin_audit_query_is_paginated_and_read_only(audit_users):
    admin, target = audit_users
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO admin_audit_events "
                "(actor_user_id, target_user_id, action, metadata) "
                "VALUES (%s, %s, %s, %s::jsonb)",
                (str(admin.id), str(target.id), "create_user", '{"role":"Doctor"}'),
            )
            cur.execute("SELECT COUNT(*) FROM admin_audit_events")
            before = cur.fetchone()[0]
        conn.commit()
    finally:
        release_test_conn(conn)

    result = list_audit_events(admin.id, limit=1, target_filter=target.id)
    assert result["limit"] == 1
    assert result["total"] >= 1
    assert len(result["items"]) <= 1
    assert all(item["target"]["id"] == str(target.id) for item in result["items"])

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM admin_audit_events")
            assert cur.fetchone()[0] == before
    finally:
        release_test_conn(conn)


def test_deleted_or_null_target_is_preserved_as_null(audit_users):
    admin, target = audit_users
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO admin_audit_events "
                "(actor_user_id, target_user_id, action, metadata) VALUES (%s, NULL, %s, '{}'::jsonb)",
                (str(admin.id), "test_null_target"),
            )
        conn.commit()
    finally:
        release_test_conn(conn)

    result = list_audit_events(admin.id, action="test_null_target")
    assert result["total"] == 1
    assert result["items"][0]["target"] is None
