import secrets

from flask import Blueprint, current_app, jsonify, request
from itsdangerous import BadSignature, BadTimeSignature, URLSafeTimedSerializer

from backend.services.auth_service import (
    get_current_user,
    login_user,
    logout_user,
)


auth_bp = Blueprint("auth", __name__)
CSRF_HEADER = "X-CSRF-Token"
CSRF_SALT = "heqms-auth-csrf"


@auth_bp.after_request
def _disable_auth_response_caching(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _csrf_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt=CSRF_SALT)


def _new_csrf_token():
    return _csrf_serializer().dumps({"nonce": secrets.token_urlsafe(32)})


def _valid_csrf_token():
    token = request.headers.get(CSRF_HEADER, "")
    if not token:
        return False
    try:
        payload = _csrf_serializer().loads(
            token,
            max_age=current_app.config["AUTH_CSRF_MAX_AGE"],
        )
        return isinstance(payload, dict) and isinstance(payload.get("nonce"), str)
    except (BadSignature, BadTimeSignature, TypeError, ValueError):
        return False


def _cookie_options():
    return {
        "httponly": current_app.config["AUTH_COOKIE_HTTPONLY"],
        "secure": current_app.config["AUTH_COOKIE_SECURE"],
        "samesite": current_app.config["AUTH_COOKIE_SAMESITE"],
        "path": current_app.config["AUTH_COOKIE_PATH"],
    }


def _clear_auth_cookie(response):
    response.set_cookie(
        current_app.config["AUTH_COOKIE_NAME"],
        "",
        max_age=0,
        expires=0,
        **_cookie_options(),
    )
    return response


@auth_bp.route("/auth/csrf", methods=["GET"])
def csrf_token():
    return jsonify({
        "csrf_token": _new_csrf_token(),
        "expires_in": current_app.config["AUTH_CSRF_MAX_AGE"],
    }), 200


@auth_bp.route("/auth/login", methods=["POST"])
def api_login():
    if not _valid_csrf_token():
        return jsonify({"error": "CSRF validation failed"}), 403

    if not request.is_json:
        return jsonify({"error": "JSON request body is required"}), 400
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "JSON request body is required"}), 400

    username = data.get("username")
    password = data.get("password")
    if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
        return jsonify({"error": "Username and password are required"}), 400

    result = login_user(username, password)
    if result is None:
        return jsonify({"error": "Invalid username or password"}), 401

    raw_token, _session, user = result
    response = jsonify({"user": user.to_dict()})
    response.set_cookie(
        current_app.config["AUTH_COOKIE_NAME"],
        raw_token,
        max_age=current_app.config["AUTH_COOKIE_MAX_AGE"],
        **_cookie_options(),
    )
    return response, 200


@auth_bp.route("/auth/me", methods=["GET"])
def api_current_user():
    raw_token = request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])
    user = get_current_user(raw_token)
    if user is None:
        return jsonify({"error": "Authentication required"}), 401
    return jsonify({"user": user.to_dict()}), 200


@auth_bp.route("/auth/logout", methods=["POST"])
def api_logout():
    if not _valid_csrf_token():
        return jsonify({"error": "CSRF validation failed"}), 403

    raw_token = request.cookies.get(current_app.config["AUTH_COOKIE_NAME"])
    logout_user(raw_token)
    response = jsonify({"success": True})
    return _clear_auth_cookie(response), 200
