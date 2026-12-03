"""Shared CSRF token validation for state-changing API requests."""

import secrets

from flask import current_app, request
from itsdangerous import BadSignature, BadTimeSignature, URLSafeTimedSerializer


CSRF_HEADER = "X-CSRF-Token"
CSRF_SALT = "heqms-auth-csrf"


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt=CSRF_SALT)


def new_csrf_token():
    return _serializer().dumps({"nonce": secrets.token_urlsafe(32)})


def valid_csrf_token():
    token = request.headers.get(CSRF_HEADER, "")
    if not token:
        return False
    try:
        payload = _serializer().loads(
            token,
            max_age=current_app.config["AUTH_CSRF_MAX_AGE"],
        )
        return isinstance(payload, dict) and isinstance(payload.get("nonce"), str)
    except (BadSignature, BadTimeSignature, TypeError, ValueError):
        return False
