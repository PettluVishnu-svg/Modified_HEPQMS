from dataclasses import dataclass
from typing import Optional
from uuid import UUID

from werkzeug.security import check_password_hash, generate_password_hash


@dataclass
class User:
    id: UUID
    username: str
    password_hash: str
    role_id: int
    role_name: str
    is_active: bool
    created_at: Optional[object] = None
    updated_at: Optional[object] = None
    last_login: Optional[object] = None

    @staticmethod
    def hash_password(password: str) -> str:
        # Import lazily to avoid the user model/service import cycle.
        from backend.services.user_service import validate_password

        validate_password(password)
        return generate_password_hash(password, method="scrypt")

    def verify_password(self, password: str) -> bool:
        if not isinstance(password, str) or not password:
            return False
        return check_password_hash(self.password_hash, password)

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "username": self.username,
            "role": self.role_name,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if hasattr(self.created_at, "isoformat") else self.created_at,
            "updated_at": self.updated_at.isoformat() if hasattr(self.updated_at, "isoformat") else self.updated_at,
            "last_login": self.last_login.isoformat() if hasattr(self.last_login, "isoformat") else self.last_login,
        }
