"""Request-level authentication and authorization decorators."""

from functools import wraps

from flask import current_app, g, jsonify, request

from backend.services import auth_service
from backend.security.permissions import ALL_CAPABILITIES, ROLE_CAPABILITIES


def _authentication_required_response():
    return jsonify({"error": "Authentication required"}), 401


def _forbidden_response():
    return jsonify({"error": "Forbidden"}), 403


def _current_user():
    """Resolve the user once per request using the existing auth service."""
    if hasattr(g, "current_user"):
        return g.current_user

    raw_token = request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])
    user = auth_service.get_current_user(raw_token)
    if user is not None and not user.is_active:
        user = None
    g.current_user = user
    return user


def require_authenticated(view):
    """Require a valid, active session and expose its user on ``g``."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = _current_user()
        if user is None:
            return _authentication_required_response()
        return view(*args, **kwargs)

    return wrapped


def require_permission(capability):
    """Require authentication and one capability from the canonical role policy."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = _current_user()
            if user is None:
                return _authentication_required_response()
            if capability not in ALL_CAPABILITIES:
                return _forbidden_response()
            allowed = ROLE_CAPABILITIES.get(user.role_name, frozenset())
            if capability not in allowed:
                return _forbidden_response()
            return view(*args, **kwargs)

        return wrapped

    return decorator

