"""Authentication orchestration independent of Flask request/response objects."""

from typing import Optional, Tuple
from uuid import UUID

from psycopg2.extras import RealDictCursor

from backend.database.connection import get_conn, release_conn
from backend.models.user import User
from backend.services.session_service import (
    create_session,
    get_valid_session,
    revoke_session,
    rotate_session as rotate_session_record,
)
from backend.services.user_service import normalize_username


def _user_from_row(row) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        password_hash=row["password_hash"],
        role_id=row["role_id"],
        role_name=row["role_name"],
        is_active=row["is_active"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_login=row["last_login"],
    )


def _find_user(where_sql: str, parameters) -> Optional[User]:
    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT u.id, u.username, u.password_hash, u.role_id, u.is_active,
                       u.created_at, u.updated_at, u.last_login, r.role_name
                FROM users u
                JOIN roles r ON r.id = u.role_id
                WHERE {where_sql}
                """,
                parameters,
            )
            row = cur.fetchone()
        conn.rollback()
        return _user_from_row(row) if row else None
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def authenticate_user(username: str, password: str) -> Optional[User]:
    """Return an active user for valid credentials, otherwise None."""
    try:
        normalized = normalize_username(username)
    except ValueError:
        return None

    user = _find_user("u.username = %s", (normalized,))
    if user is None or not user.is_active:
        return None
    try:
        return user if user.verify_password(password) else None
    except (TypeError, ValueError):
        return None


def login_user(username: str, password: str):
    """Authenticate and create a session; return None on any credential failure."""
    user = authenticate_user(username, password)
    if user is None:
        return None
    raw_token, session = create_session(user.id)
    return raw_token, session, user


def get_current_user(raw_token: Optional[str]) -> Optional[User]:
    """Resolve an active user from a valid raw session token."""
    if not raw_token:
        return None
    session = get_valid_session(raw_token)
    if session is None:
        return None
    user = _find_user("u.id = %s", (str(session.user_id),))
    if user is None or not user.is_active:
        revoke_session(raw_token)
        return None
    return user


def logout_user(raw_token: Optional[str]) -> bool:
    """Revoke a token if present; repeated logout is harmless."""
    if not raw_token:
        return False
    return revoke_session(raw_token)


def rotate_session(old_token: str, user_id: UUID, user_agent=None, ip_address=None):
    """Delegate atomic session replacement to the session service."""
    return rotate_session_record(old_token, user_id, user_agent, ip_address)
