"""Canonical authorization capabilities and the approved role policy."""

MANAGE_USERS = "manage_users"
MANAGE_ROLES = "manage_roles"
VIEW_AUDIT_LOGS = "view_audit_logs"
VIEW_QUEUE = "view_queue"
VIEW_STATISTICS = "view_statistics"
VIEW_HISTORY = "view_history"
REGISTER_PATIENT = "register_patient"
REQUEST_PRIORITY_SUGGESTION = "request_priority_suggestion"
UPDATE_PRIORITY = "update_priority"
ADMIT_PATIENT = "admit_patient"
REMOVE_PATIENT = "remove_patient"

ALL_CAPABILITIES = frozenset({
    MANAGE_USERS,
    MANAGE_ROLES,
    VIEW_AUDIT_LOGS,
    VIEW_QUEUE,
    VIEW_STATISTICS,
    VIEW_HISTORY,
    REGISTER_PATIENT,
    REQUEST_PRIORITY_SUGGESTION,
    UPDATE_PRIORITY,
    ADMIT_PATIENT,
    REMOVE_PATIENT,
})

ROLE_CAPABILITIES = {
    "Admin": frozenset({MANAGE_USERS, MANAGE_ROLES, VIEW_AUDIT_LOGS}),
    "Doctor": frozenset({
        VIEW_QUEUE,
        VIEW_STATISTICS,
        VIEW_HISTORY,
        REGISTER_PATIENT,
        REQUEST_PRIORITY_SUGGESTION,
        UPDATE_PRIORITY,
        ADMIT_PATIENT,
        REMOVE_PATIENT,
    }),
    "Triage Staff": frozenset({VIEW_QUEUE, VIEW_STATISTICS, VIEW_HISTORY}),
    "Receptionist": frozenset({REGISTER_PATIENT}),
}

