from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Role:
    id: int
    role_name: str
    description: str
    created_at: Optional[object] = None


PREDEFINED_ROLES = (
    ("Admin", "Full system administration access"),
    ("Doctor", "Clinical and queue management access"),
    ("Triage Staff", "Patient intake and AI triage suggestion access"),
    ("Receptionist", "Limited patient registration and demographic access"),
)
