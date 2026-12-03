"""Administrative read-only API routes."""

from datetime import datetime, timezone
from uuid import UUID

from flask import Blueprint, g, jsonify, request

from backend.security.authorization import require_permission
from backend.security.permissions import VIEW_AUDIT_LOGS
from backend.services.admin_audit_service import AuditQueryError, list_audit_events


admin_bp = Blueprint("admin", __name__)


def _integer_arg(name, default):
    value = request.args.get(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise AuditQueryError(f"Invalid {name}") from exc
    if name == "limit" and not 1 <= parsed <= 100:
        raise AuditQueryError("limit must be between 1 and 100")
    if name == "offset" and parsed < 0:
        raise AuditQueryError("offset must be non-negative")
    return parsed


def _date_arg(name):
    value = request.args.get(name)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError) as exc:
        raise AuditQueryError(f"Invalid {name}") from exc


def _uuid_arg(name):
    value = request.args.get(name)
    if value is None:
        return None
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise AuditQueryError(f"Invalid {name}") from exc


@admin_bp.route("/admin/audit-events", methods=["GET"])
@require_permission(VIEW_AUDIT_LOGS)
def audit_events():
    try:
        result = list_audit_events(
            g.current_user.id,
            limit=_integer_arg("limit", 50),
            offset=_integer_arg("offset", 0),
            action=request.args.get("action"),
            actor_filter=_uuid_arg("actor_user_id"),
            target_filter=_uuid_arg("target_user_id"),
            start_date=_date_arg("start_date"),
            end_date=_date_arg("end_date"),
        )
    except AuditQueryError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        return jsonify({"error": "Unable to retrieve audit events"}), 500
    return jsonify(result), 200
