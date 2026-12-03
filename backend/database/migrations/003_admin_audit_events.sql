CREATE TABLE IF NOT EXISTS admin_audit_events (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    actor_user_id   UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    target_user_id  UUID REFERENCES users(id) ON DELETE SET NULL,
    action          VARCHAR(50) NOT NULL,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_admin_audit_actor
    ON admin_audit_events (actor_user_id);
CREATE INDEX IF NOT EXISTS idx_admin_audit_target
    ON admin_audit_events (target_user_id);
CREATE INDEX IF NOT EXISTS idx_admin_audit_occurred_at
    ON admin_audit_events (occurred_at);
