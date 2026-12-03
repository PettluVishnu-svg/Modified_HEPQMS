"""Administrative user-management and audit API routes."""

from datetime import datetime, timezone
from uuid import UUID

from flask import Blueprint, g, jsonify, request

from backend.security.authorization import require_permission
from backend.security.csrf import valid_csrf_token
from backend.security.permissions import MANAGE_ROLES, MANAGE_USERS, VIEW_AUDIT_LOGS
from backend.services.admin_audit_service import AuditQueryError, list_audit_events
from backend.services import admin_user_service


admin_bp = Blueprint("admin", __name__)


def _error_response(exc):
    if isinstance(exc, admin_user_service.UserNotFoundError):
        return jsonify({"error": "User not found"}), 404
    if isinstance(exc, admin_user_service.UserConflictError):
        return jsonify({"error": "Username is already in use"}), 409
    if isinstance(exc, admin_user_service.UserPermissionError):
        return jsonify({"error": str(exc)}), 403
    if isinstance(exc, (ValueError, admin_user_service.AdminUserError)):
        return jsonify({"error": str(exc)}), 400
    return jsonify({"error": "Internal server error"}), 500


def _mutation_guard():
    if not valid_csrf_token():
        return jsonify({"error": "CSRF validation failed"}), 403
    if not request.is_json:
        return jsonify({"error": "JSON request body is required"}), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "JSON request body is required"}), 400
    return body


def _require_fields(body, fields):
    if set(body) != set(fields):
        return jsonify({"error": "Invalid request fields"}), 400
    return None


def _require_strings(body, fields):
    if any(not isinstance(body[field], str) for field in fields):
        return jsonify({"error": "Invalid request fields"}), 400
    return None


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


def _path_uuid(value):
    try:
        return str(UUID(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Invalid user ID") from exc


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


@admin_bp.route("/admin/users", methods=["GET"])
@require_permission(MANAGE_USERS)
def users():
    try:
        return jsonify({"users": admin_user_service.list_users(g.current_user.id)}), 200
    except Exception as exc:
        return _error_response(exc)


@admin_bp.route("/admin/users/<user_id>", methods=["GET"])
@require_permission(MANAGE_USERS)
def user_detail(user_id):
    try:
        return jsonify(admin_user_service.get_user(g.current_user.id, _path_uuid(user_id))), 200
    except Exception as exc:
        return _error_response(exc)


@admin_bp.route("/admin/users", methods=["POST"])
@require_permission(MANAGE_USERS)
@require_permission(MANAGE_ROLES)
def create_user():
    body = _mutation_guard()
    if not isinstance(body, dict):
        return body
    invalid = _require_fields(body, {"username", "password", "role"})
    if invalid:
        return invalid
    invalid = _require_strings(body, {"username", "password", "role"})
    if invalid:
        return invalid
    try:
        result = admin_user_service.create_user(
            g.current_user.id, body["username"], body["password"], body["role"]
        )
        return jsonify(result), 201
    except Exception as exc:
        return _error_response(exc)


@admin_bp.route("/admin/users/<user_id>", methods=["PATCH"])
@require_permission(MANAGE_USERS)
def update_user(user_id):
    body = _mutation_guard()
    if not isinstance(body, dict):
        return body
    invalid = _require_fields(body, {"username"})
    if invalid:
        return invalid
    invalid = _require_strings(body, {"username"})
    if invalid:
        return invalid
    try:
        return jsonify(admin_user_service.update_user_details(
            g.current_user.id, _path_uuid(user_id), body["username"]
        )), 200
    except Exception as exc:
        return _error_response(exc)


@admin_bp.route("/admin/users/<user_id>/status", methods=["PATCH"])
@require_permission(MANAGE_USERS)
def update_user_status(user_id):
    body = _mutation_guard()
    if not isinstance(body, dict):
        return body
    invalid = _require_fields(body, {"is_active"})
    if invalid:
        return invalid
    if type(body["is_active"]) is not bool:
        return jsonify({"error": "is_active must be a boolean"}), 400
    try:
        return jsonify(admin_user_service.set_user_active(
            g.current_user.id, _path_uuid(user_id), body["is_active"]
        )), 200
    except Exception as exc:
        return _error_response(exc)


@admin_bp.route("/admin/users/<user_id>/role", methods=["PATCH"])
@require_permission(MANAGE_USERS)
@require_permission(MANAGE_ROLES)
def update_user_role(user_id):
    body = _mutation_guard()
    if not isinstance(body, dict):
        return body
    invalid = _require_fields(body, {"role"})
    if invalid:
        return invalid
    invalid = _require_strings(body, {"role"})
    if invalid:
        return invalid
    try:
        return jsonify(admin_user_service.assign_role(
            g.current_user.id, _path_uuid(user_id), body["role"]
        )), 200
    except Exception as exc:
        return _error_response(exc)


@admin_bp.route("/admin/users/<user_id>/password", methods=["POST"])
@require_permission(MANAGE_USERS)
def reset_user_password(user_id):
    body = _mutation_guard()
    if not isinstance(body, dict):
        return body
    invalid = _require_fields(body, {"password"})
    if invalid:
        return invalid
    invalid = _require_strings(body, {"password"})
    if invalid:
        return invalid
    try:
        admin_user_service.reset_password(g.current_user.id, _path_uuid(user_id), body["password"])
        return "", 204
    except Exception as exc:
        return _error_response(exc)
