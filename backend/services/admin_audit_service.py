"""Read-only administrative audit-event retrieval."""

from datetime import datetime
from uuid import UUID

from psycopg2.extras import RealDictCursor

from backend.database.connection import get_conn, release_conn
from backend.services.admin_user_service import _lock_admin_actor


_SAFE_METADATA_KEYS = {
    "create_user": {"role"},
    "update_user": {"username_changed"},
    "assign_role": {"role"},
    "revoke_sessions": {"count"},
}


class AuditQueryError(ValueError):
    """Raised when an audit query parameter is invalid."""


def _uuid_text(value, field_name):
    try:
        return str(value if isinstance(value, UUID) else UUID(str(value)))
    except (AttributeError, TypeError, ValueError) as exc:
        raise AuditQueryError(f"Invalid {field_name}") from exc


def _safe_metadata(action, metadata):
    if not isinstance(metadata, dict):
        return {}
    allowed = _SAFE_METADATA_KEYS.get(action, set())
    return {key: metadata[key] for key in allowed if key in metadata}


def _event(row):
    return {
        "id": str(row["id"]),
        "actor": {
            "id": str(row["actor_id"]),
            "username": row["actor_username"],
        },
        "target": (
            {
                "id": str(row["target_id"]),
                "username": row["target_username"],
            }
            if row["target_id"] is not None
            else None
        ),
        "action": row["action"],
        "occurred_at": row["occurred_at"].isoformat(),
        "metadata": _safe_metadata(row["action"], row["metadata"]),
    }


def list_audit_events(
    actor_user_id,
    *,
    limit=50,
    offset=0,
    action=None,
    actor_filter=None,
    target_filter=None,
    start_date=None,
    end_date=None,
):
    """Return filtered administrative events for an authorized Admin.

    The actor is supplied by the authenticated request context, never by a
    client query parameter. Both count and item queries use the same filters.
    """
    if not isinstance(limit, int) or not 1 <= limit <= 100:
        raise AuditQueryError("limit must be between 1 and 100")
    if not isinstance(offset, int) or offset < 0:
        raise AuditQueryError("offset must be non-negative")
    if action is not None and (not isinstance(action, str) or not action or len(action) > 50):
        raise AuditQueryError("Invalid action")
    actor_filter = _uuid_text(actor_filter, "actor_user_id") if actor_filter is not None else None
    target_filter = _uuid_text(target_filter, "target_user_id") if target_filter is not None else None
    if start_date is not None and not isinstance(start_date, datetime):
        raise AuditQueryError("Invalid start_date")
    if end_date is not None and not isinstance(end_date, datetime):
        raise AuditQueryError("Invalid end_date")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise AuditQueryError("start_date must not be later than end_date")

    conditions = []
    params = []
    if action is not None:
        conditions.append("e.action = %s")
        params.append(action)
    if actor_filter is not None:
        conditions.append("e.actor_user_id = %s::uuid")
        params.append(actor_filter)
    if target_filter is not None:
        conditions.append("e.target_user_id = %s::uuid")
        params.append(target_filter)
    if start_date is not None:
        conditions.append("e.occurred_at >= %s")
        params.append(start_date)
    if end_date is not None:
        conditions.append("e.occurred_at <= %s")
        params.append(end_date)

    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    base = (
        "FROM admin_audit_events e "
        "JOIN users actor ON actor.id = e.actor_user_id "
        "LEFT JOIN users target ON target.id = e.target_user_id"
    )

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            _lock_admin_actor(cur, actor_user_id)
            cur.execute("SELECT COUNT(*) AS total " + base + where, tuple(params))
            total = int(cur.fetchone()["total"])
            cur.execute(
                """
                SELECT e.id, e.actor_user_id AS actor_id,
                       actor.username AS actor_username,
                       e.target_user_id AS target_id,
                       target.username AS target_username,
                       e.action, e.occurred_at, e.metadata
                """ + base + where +
                " ORDER BY e.occurred_at DESC, e.id DESC LIMIT %s OFFSET %s",
                tuple(params) + (limit, offset),
            )
            items = [_event(row) for row in cur.fetchall()]
        conn.rollback()
        return {"items": items, "limit": limit, "offset": offset, "total": total}
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)
