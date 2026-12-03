import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from backend.database.connection import get_test_conn, release_test_conn
from backend.services import admin_user_service as admin
from backend.services.user_service import create_user


pytestmark = pytest.mark.db


@pytest.fixture
def admin_users(db):
    suffix = uuid.uuid4().hex[:12]
    actor = create_user(f"admin_{suffix}", "admin-password-12", "Admin")
    target = create_user(f"staff_{suffix}", "staff-password-12", "Doctor")
    created_user_ids = [actor.id, target.id]
    yield actor, target, created_user_ids

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            user_ids = [str(user_id) for user_id in created_user_ids]
            cur.execute(
                """
                DELETE FROM admin_audit_events
                WHERE actor_user_id = ANY(%s::uuid[])
                   OR target_user_id = ANY(%s::uuid[])
                """,
                (user_ids, user_ids),
            )
            cur.execute(
                "DELETE FROM user_sessions WHERE user_id = ANY(%s::uuid[])",
                (user_ids,),
            )
            cur.execute(
                "DELETE FROM users WHERE id = ANY(%s::uuid[])",
                (user_ids,),
            )
        conn.commit()
    finally:
        release_test_conn(conn)


def test_admin_can_create_list_lookup_and_assign_role(admin_users):
    actor, target, created_user_ids = admin_users
    username = f"new_staff_{uuid.uuid4().hex[:12]}"
    created = admin.create_user(actor.id, username, "new-password-12", "Receptionist")
    created_user_ids.append(uuid.UUID(created["id"]))
    assert created["role"] == "Receptionist"
    assert "password_hash" not in created

    users = admin.list_users(actor.id)
    assert {user["username"] for user in users} >= {actor.username, target.username, username}

    found = admin.get_user(actor.id, target.id)
    assert found["id"] == str(target.id)

    changed = admin.assign_role(actor.id, target.id, "Triage Staff")
    assert changed["role"] == "Triage Staff"


def test_deactivation_revokes_sessions_and_writes_audit(admin_users):
    actor, target, _created_users = admin_users
    from backend.services.session_service import create_session, get_valid_session

    raw_token, _session = create_session(target.id)
    updated = admin.set_user_active(actor.id, target.id, False)
    assert updated["is_active"] is False
    assert get_valid_session(raw_token) is None

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT action FROM admin_audit_events WHERE actor_user_id = %s AND target_user_id = %s",
                (actor.id, target.id),
            )
            assert {row[0] for row in cur.fetchall()} >= {"deactivate_user"}
    finally:
        release_test_conn(conn)

    assert admin.set_user_active(actor.id, target.id, True)["is_active"] is True


def test_self_and_last_admin_protections(admin_users):
    actor, _target, _created_users = admin_users
    with pytest.raises(admin.UserPermissionError, match="own account"):
        admin.set_user_active(actor.id, actor.id, False)
    with pytest.raises(admin.UserPermissionError, match="own role"):
        admin.assign_role(actor.id, actor.id, "Doctor")


def test_last_active_admin_invariant_rejects_self_deactivation_without_changes(admin_users):
    actor, _target, _created_users = admin_users
    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM users u JOIN roles r ON r.id = u.role_id "
                "WHERE r.role_name = 'Admin' AND u.is_active = TRUE"
            )
            baseline = cur.fetchone()[0]
            assert baseline >= 1
            cur.execute(
                "SELECT COUNT(*) FROM admin_audit_events WHERE target_user_id = %s",
                (actor.id,),
            )
            audit_before = cur.fetchone()[0]
    finally:
        release_test_conn(conn)

    with pytest.raises(admin.UserPermissionError):
        admin.set_user_active(actor.id, actor.id, False)

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT is_active FROM users WHERE id = %s", (actor.id,))
            assert cur.fetchone()[0] is True
            cur.execute(
                "SELECT COUNT(*) FROM admin_audit_events WHERE target_user_id = %s",
                (actor.id,),
            )
            assert cur.fetchone()[0] == audit_before
    finally:
        release_test_conn(conn)


def test_multiple_active_admins_allow_other_admin_transition(admin_users):
    actor, _target, created_user_ids = admin_users
    second_admin = create_user(
        f"second_admin_{uuid.uuid4().hex[:12]}", "second-admin-12", "Admin"
    )
    created_user_ids.append(second_admin.id)

    demoted = admin.assign_role(actor.id, second_admin.id, "Doctor")
    assert demoted["role"] == "Doctor"

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM users u JOIN roles r ON r.id = u.role_id "
                "WHERE r.role_name = 'Admin' AND u.is_active = TRUE"
            )
            assert cur.fetchone()[0] >= 1
    finally:
        release_test_conn(conn)


def test_rejected_admin_transition_leaves_no_success_audit_event(admin_users):
    actor, _target, _created_users = admin_users
    with pytest.raises(admin.UserPermissionError):
        admin.assign_role(actor.id, actor.id, "Receptionist")

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM admin_audit_events "
                "WHERE actor_user_id = %s AND target_user_id = %s AND action = 'assign_role'",
                (actor.id, actor.id),
            )
            assert cur.fetchone()[0] == 0
    finally:
        release_test_conn(conn)


def test_concurrent_cross_demotion_preserves_active_admin(admin_users):
    actor, _target, created_user_ids = admin_users
    second_admin = create_user(
        f"concurrent_admin_{uuid.uuid4().hex[:12]}", "concurrent-admin-12", "Admin"
    )
    created_user_ids.append(second_admin.id)
    barrier = Barrier(2)

    def demote(actor_id, target_id):
        barrier.wait()
        try:
            return admin.assign_role(actor_id, target_id, "Doctor")
        except Exception as exc:  # Result is asserted below; no error is hidden.
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(
            lambda pair: demote(*pair),
            ((actor.id, second_admin.id), (second_admin.id, actor.id)),
        ))

    successes = [result for result in results if isinstance(result, dict)]
    failures = [result for result in results if isinstance(result, admin.UserPermissionError)]
    assert len(successes) == 1
    assert len(failures) == 1

    conn = get_test_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM users u JOIN roles r ON r.id = u.role_id "
                "WHERE r.role_name = 'Admin' AND u.is_active = TRUE"
            )
            assert cur.fetchone()[0] >= 1
            cur.execute(
                "SELECT r.role_name FROM users u JOIN roles r ON r.id = u.role_id "
                "WHERE u.id IN (%s, %s) ORDER BY r.role_name",
                (actor.id, second_admin.id),
            )
            assert {row[0] for row in cur.fetchall()} == {"Admin", "Doctor"}
    finally:
        release_test_conn(conn)

