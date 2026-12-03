import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from uuid import UUID

from psycopg2.extras import RealDictCursor

from backend.database.connection import get_conn, release_conn
from backend.models.session import UserSession


IDLE_TIMEOUT = timedelta(minutes=30)
ABSOLUTE_TIMEOUT = timedelta(hours=8)


def generate_session_token() -> str:
    """Generate an opaque token suitable for delivery in an HTTP-only cookie."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    if not isinstance(token, str) or not token:
        raise ValueError("Session token is required")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _session_from_row(row) -> UserSession:
    return UserSession(
        id=row["id"],
        user_id=row["user_id"],
        token_hash=row["token_hash"],
        created_at=row["created_at"],
        last_activity_at=row["last_activity_at"],
        expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
        user_agent=row["user_agent"],
        ip_address=str(row["ip_address"]) if row["ip_address"] is not None else None,
    )


def _insert_session(cur, user_id, token_hash, expires_at, user_agent=None, ip_address=None):
    """Insert a session using the caller's transaction and return its row."""
    cur.execute(
        """
        INSERT INTO user_sessions
            (user_id, token_hash, created_at, last_activity_at, expires_at,
             user_agent, ip_address)
        VALUES
            (%s, %s, NOW(), NOW(), %s, %s, %s)
        RETURNING id, user_id, token_hash, created_at, last_activity_at,
                  expires_at, revoked_at, user_agent, ip_address
        """,
        (str(user_id), token_hash, expires_at, user_agent, ip_address),
    )
    return cur.fetchone()


def create_session(
    user_id: UUID,
    user_agent: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> Tuple[str, UserSession]:
    """Create a session and return the raw token once plus safe session metadata."""
    raw_token = generate_session_token()
    token_hash = hash_session_token(raw_token)

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT is_active FROM users WHERE id = %s FOR UPDATE",
                (str(user_id),),
            )
            user_row = cur.fetchone()
            if user_row is None or not user_row["is_active"]:
                raise ValueError("Cannot create a session for an inactive or nonexistent user")

            cur.execute("SELECT NOW() + %s AS expires_at", (ABSOLUTE_TIMEOUT,))
            expires_at = cur.fetchone()["expires_at"]
            row = _insert_session(cur, user_id, token_hash, expires_at, user_agent, ip_address)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)

    return raw_token, _session_from_row(row)


def get_valid_session(token: str, now: Optional[datetime] = None) -> Optional[UserSession]:
    """Load, validate, and touch a session if it is not revoked or expired."""
    token_hash = hash_session_token(token)
    current_time = now or datetime.now(timezone.utc)

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, user_id, token_hash, created_at, last_activity_at,
                       expires_at, revoked_at, user_agent, ip_address
                FROM user_sessions
                WHERE token_hash = %s
                  AND revoked_at IS NULL
                FOR UPDATE
                """,
                (token_hash,),
            )
            row = cur.fetchone()
            if row is None:
                conn.commit()
                return None

            session = _session_from_row(row)
            idle_deadline = session.last_activity_at + IDLE_TIMEOUT
            if current_time >= session.expires_at or current_time >= idle_deadline:
                cur.execute(
                    "UPDATE user_sessions SET revoked_at = NOW() WHERE id = %s",
                    (session.id,),
                )
                conn.commit()
                return None

            cur.execute(
                """
                UPDATE user_sessions
                SET last_activity_at = NOW()
                WHERE id = %s AND revoked_at IS NULL
                RETURNING id, user_id, token_hash, created_at, last_activity_at,
                          expires_at, revoked_at, user_agent, ip_address
                """,
                (session.id,),
            )
            refreshed = cur.fetchone()
        conn.commit()
        return _session_from_row(refreshed)
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def revoke_session(token: str) -> bool:
    token_hash = hash_session_token(token)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE user_sessions
                SET revoked_at = COALESCE(revoked_at, NOW())
                WHERE token_hash = %s AND revoked_at IS NULL
                """,
                (token_hash,),
            )
            revoked = cur.rowcount > 0
        conn.commit()
        return revoked
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)


def rotate_session(
    old_token: str,
    user_id: UUID,
    user_agent: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> Optional[Tuple[str, UserSession]]:
    """Atomically replace a valid session with a new session."""
    old_token_hash = hash_session_token(old_token)
    raw_token = generate_session_token()
    new_token_hash = hash_session_token(raw_token)
    current_time = datetime.now(timezone.utc)

    conn = get_conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT s.id, s.user_id, s.token_hash, s.created_at,
                       s.last_activity_at, s.expires_at, s.revoked_at,
                       s.user_agent, s.ip_address, u.is_active
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = %s AND s.user_id = %s
                  AND s.revoked_at IS NULL
                FOR UPDATE OF s, u
                """,
                (old_token_hash, str(user_id)),
            )
            old_row = cur.fetchone()
            if old_row is None:
                conn.rollback()
                return None

            old_session = _session_from_row(old_row)
            if (
                not old_row["is_active"]
                or current_time >= old_session.expires_at
                or current_time >= old_session.last_activity_at + IDLE_TIMEOUT
            ):
                conn.rollback()
                return None

            new_row = _insert_session(
                cur,
                user_id,
                new_token_hash,
                old_session.expires_at,
                user_agent,
                ip_address,
            )
            cur.execute(
                "UPDATE user_sessions SET revoked_at = NOW() WHERE id = %s",
                (old_session.id,),
            )
        conn.commit()
        return raw_token, _session_from_row(new_row)
    except Exception:
        conn.rollback()
        raise
    finally:
        release_conn(conn)
