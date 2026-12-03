"""Transactional administrative user and role management services."""

from uuid import UUID

from psycopg2 import errors
from psycopg2.extras import Json, RealDictCursor

from backend.database.connection import get_conn, release_conn
from backend.models.role import PREDEFINED_ROLES
from backend.models.user import User
from backend.security.permissions import MANAGE_ROLES, MANAGE_USERS, ROLE_CAPABILITIES
from backend.services.user_service import (
    get_role_id,
    normalize_username,
    validate_password,
)


ADMIN_LOCK_NAME = "heqms_admin_user_management"


class AdminUserError(ValueError):
    """Base class for expected administrative user-management failures."""


class UserNotFoundError(AdminUserError):
    pass


class UserConflictError(AdminUserError):
    pass


class UserPermissionError(AdminUserError):
    pass


def _user_uuid(value):
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise UserNotFoundError("User not found") from exc


def _safe_user(row):
    return {
        "id": str(row["id"]),
        "username": row["username"],
        "role": row["role_name"],
        "is_active": row["is_active"],
        "created_at": row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else row["created_at"],
        "updated_at": row["updated_at"].isoformat() if hasattr(row["updated_at"], "isoformat") else row["updated_at"],
        "last_login": row["last_login"].isoformat() if hasattr(row["last_login"], "isoformat") else row["last_login"],
    }


def _user_select():
    return """
        SELECT u.id, u.username, u.role_id, u.is_active,
               u.created_at, u.updated_at, u.last_login, r.role_name
        FROM users u
        JOIN roles r ON r.id = u.role_id
    """


def _lock_admin_actor(cur, actor_user_id):
    actor_id = _user_uuid(actor_user_id)
    cur.execute(
        """
        SELECT u.id, u.is_active, r.role_name
        FROM users u
        JOIN roles r ON r.id = u.role_id
        WHERE u.id = %s
        FOR UPDATE
        """,
        (str(actor_id),),
    )
    actor = cur.fetchone()
    actor_capabilities = ROLE_CAPABILITIES.get(actor["role_name"], frozenset()) if actor else frozenset()
    if (
        actor is None
        or not actor["is_active"]
        or not {MANAGE_USERS, MANAGE_ROLES}.issubset(actor_capabilities)
    ):
        raise UserPermissionError("Active Admin privileges are required")
    return actor_id


def _lock_target(cur, target_user_id):
    target_id = _user_uuid(target_user_id)
    cur.execute(
        _user_select() + " WHERE u.id = %s FOR UPDATE",
        (str(target_id),),
    )
    row = cur.fetchone()
    if row is None:
        raise UserNotFoundError("User not found")
    return target_id, row


def _lock_admin_serialization(cur):
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (ADMIN_LOCK_NAME,))


def _active_admin_count(cur):
    cur.execute(
        """
        SELECT COUNT(*) AS count
        FROM users u
        JOIN roles r ON r.id = u.role_id
        WHERE r.role_name = 'Admin' AND u.is_active = TRUE
        """
    )
    return int(cur.fetchone()["count"])


def _write_admin_audit(cur, actor_user_id, target_user_id, action, metadata=None):
    cur.execute(
        """
        INSERT INTO admin_audit_events
            (actor_user_id, target_user_id, action, metadata)
        VALUES (%s, %s, %s, %s)
        """,
        (
            str(actor_user_id),
            str(target_user_id) if target_user_id is not None else None,
            action,
            Json(metadata or {}),
        ),
    )


def _finish(conn, row=None):
    conn.commit()
    return _safe_user(row) if row is not None else None


def list_users(actor_user_id):
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_actor(cur, actor_user_id)
            cur.execute(_user_select() + " ORDER BY u.username")
            rows = cur.fetchall()
        conn.rollback()
        return [_safe_user(row) for row in rows]
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def get_user(actor_user_id, user_id):
    actor_id = _user_uuid(actor_user_id)
    target_id = _user_uuid(user_id)
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_actor(cur, actor_id)
            cur.execute(_user_select() + " WHERE u.id = %s", (str(target_id),))
            row = cur.fetchone()
        conn.rollback()
        if row is None:
            raise UserNotFoundError("User not found")
        return _safe_user(row)
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def create_user(actor_user_id, username, password, role_name):
    normalized = normalize_username(username)
    validate_password(password)
    role_id = get_role_id(role_name)
    actor_id = _user_uuid(actor_user_id)
    password_hash = User.hash_password(password)

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_actor(cur, actor_id)
            cur.execute(
                """
                INSERT INTO users (username, password_hash, role_id, is_active)
                VALUES (%s, %s, %s, TRUE)
                RETURNING id, username, role_id, is_active,
                          created_at, updated_at, last_login
                """,
                (normalized, password_hash, role_id),
            )
            row = cur.fetchone()
            cur.execute("SELECT role_name FROM roles WHERE id = %s", (role_id,))
            row["role_name"] = cur.fetchone()["role_name"]
            _write_admin_audit(cur, actor_id, row["id"], "create_user", {"role": role_name})
        return _finish(conn, row)
    except errors.UniqueViolation as exc:
        conn.rollback()
        raise UserConflictError("Username is already in use") from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def update_user_details(actor_user_id, target_user_id, username=None):
    actor_id = _user_uuid(actor_user_id)
    target_id = _user_uuid(target_user_id)
    normalized = normalize_username(username) if username is not None else None
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_actor(cur, actor_id)
            _lock_target(cur, target_id)
            if normalized is None:
                cur.execute(_user_select() + " WHERE u.id = %s", (str(target_id),))
            else:
                cur.execute(
                    "UPDATE users SET username = %s, updated_at = NOW() WHERE id = %s",
                    (normalized, str(target_id)),
                )
                cur.execute(_user_select() + " WHERE u.id = %s", (str(target_id),))
            row = cur.fetchone()
            _write_admin_audit(cur, actor_id, target_id, "update_user", {"username_changed": normalized is not None})
        return _finish(conn, row)
    except errors.UniqueViolation as exc:
        conn.rollback()
        raise UserConflictError("Username is already in use") from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def set_user_active(actor_user_id, target_user_id, is_active):
    actor_id = _user_uuid(actor_user_id)
    target_id = _user_uuid(target_user_id)
    if not isinstance(is_active, bool):
        raise ValueError("is_active must be a boolean")
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_serialization(cur)
            _lock_admin_actor(cur, actor_id)
            _, target = _lock_target(cur, target_id)
            if not is_active and actor_id == target_id:
                raise UserPermissionError("An Admin cannot deactivate their own account")
            if not is_active and target["is_active"] and target["role_name"] == "Admin":
                if _active_admin_count(cur) <= 1:
                    raise UserPermissionError("The last active Admin cannot be deactivated")
            cur.execute(
                "UPDATE users SET is_active = %s, updated_at = NOW() WHERE id = %s",
                (is_active, str(target_id)),
            )
            if not is_active:
                cur.execute(
                    "UPDATE user_sessions SET revoked_at = COALESCE(revoked_at, NOW()) "
                    "WHERE user_id = %s AND revoked_at IS NULL",
                    (str(target_id),),
                )
            cur.execute(_user_select() + " WHERE u.id = %s", (str(target_id),))
            row = cur.fetchone()
            _write_admin_audit(cur, actor_id, target_id, "activate_user" if is_active else "deactivate_user")
        return _finish(conn, row)
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def assign_role(actor_user_id, target_user_id, role_name):
    actor_id = _user_uuid(actor_user_id)
    target_id = _user_uuid(target_user_id)
    role_id = get_role_id(role_name)
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_serialization(cur)
            _lock_admin_actor(cur, actor_id)
            _, target = _lock_target(cur, target_id)
            if actor_id == target_id:
                raise UserPermissionError("An Admin cannot change their own role")
            if (
                target["is_active"]
                and target["role_name"] == "Admin"
                and role_name != "Admin"
                and _active_admin_count(cur) <= 1
            ):
                raise UserPermissionError("The last active Admin cannot be demoted")
            cur.execute(
                "UPDATE users SET role_id = %s, updated_at = NOW() WHERE id = %s",
                (role_id, str(target_id)),
            )
            cur.execute(_user_select() + " WHERE u.id = %s", (str(target_id),))
            row = cur.fetchone()
            _write_admin_audit(cur, actor_id, target_id, "assign_role", {"role": role_name})
        return _finish(conn, row)
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def reset_password(actor_user_id, target_user_id, password):
    actor_id = _user_uuid(actor_user_id)
    target_id = _user_uuid(target_user_id)
    validate_password(password)
    password_hash = User.hash_password(password)
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_actor(cur, actor_id)
            _lock_target(cur, target_id)
            cur.execute(
                "UPDATE users SET password_hash = %s, updated_at = NOW() WHERE id = %s",
                (password_hash, str(target_id)),
            )
            cur.execute(
                "UPDATE user_sessions SET revoked_at = COALESCE(revoked_at, NOW()) "
                "WHERE user_id = %s AND revoked_at IS NULL",
                (str(target_id),),
            )
            _write_admin_audit(cur, actor_id, target_id, "reset_password")
        _finish(conn)
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def revoke_all_sessions(actor_user_id, target_user_id):
    actor_id = _user_uuid(actor_user_id)
    target_id = _user_uuid(target_user_id)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            _lock_admin_actor(cur, actor_id)
            _lock_target(cur, target_id)
            cur.execute(
                "UPDATE user_sessions SET revoked_at = COALESCE(revoked_at, NOW()) "
                "WHERE user_id = %s AND revoked_at IS NULL",
                (str(target_id),),
            )
            revoked = cur.rowcount
            _write_admin_audit(cur, actor_id, target_id, "revoke_sessions", {"count": revoked})
        _finish(conn)
        return revoked
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)
