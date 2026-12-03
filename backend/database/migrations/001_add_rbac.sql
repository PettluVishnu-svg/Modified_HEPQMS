CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

CREATE TABLE IF NOT EXISTS roles (
    id          SERIAL PRIMARY KEY,
    role_name   VARCHAR(50) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    username      VARCHAR(100) NOT NULL,
    password_hash TEXT NOT NULL,
    role_id       INTEGER NOT NULL REFERENCES roles(id),
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_login    TIMESTAMPTZ
);

DO $$
DECLARE
    missing text;
BEGIN
    SELECT string_agg(expected.column_name, ', ')
    INTO missing
    FROM (
        VALUES ('id'), ('username'), ('password_hash'), ('role_id'),
               ('is_active'), ('created_at'), ('updated_at'), ('last_login')
    ) AS expected(column_name)
    WHERE NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'users'
          AND column_name = expected.column_name
    );
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Incompatible users table: missing required columns: %', missing;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name = 'roles'
    ) THEN
        SELECT string_agg(expected.column_name, ', ')
        INTO missing
        FROM (
            VALUES ('id'), ('role_name'), ('description'), ('created_at')
        ) AS expected(column_name)
        WHERE NOT EXISTS (
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'roles'
              AND column_name = expected.column_name
        );
        IF missing IS NOT NULL THEN
            RAISE EXCEPTION 'Incompatible roles table: missing required columns: %', missing;
        END IF;
    END IF;
END $$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'u'
          AND c.conrelid = 'roles'::regclass
          AND a.attname = 'role_name'
    ) THEN
        ALTER TABLE roles
            ADD CONSTRAINT uq_roles_role_name UNIQUE (role_name);
    END IF;
END $$;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint c
        WHERE c.conname = 'fk_audit_log_user'
          AND c.conrelid = 'audit_log'::regclass
          AND (
              c.contype <> 'f'
              OR c.confrelid <> 'users'::regclass
          )
    ) THEN
        RAISE EXCEPTION 'Incompatible audit_log FK: fk_audit_log_user has an unexpected target';
    END IF;
END $$;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM users
        GROUP BY username
        HAVING COUNT(*) > 1
    ) THEN
        RAISE EXCEPTION 'Incompatible users table: duplicate usernames prevent RBAC migration';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'u'
          AND c.conrelid = 'users'::regclass
          AND a.attname = 'username'
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT uq_users_username UNIQUE (username);
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'f'
          AND c.conrelid = 'users'::regclass
          AND a.attname = 'role_id'
          AND c.confrelid <> 'roles'::regclass
    ) THEN
        RAISE EXCEPTION 'Incompatible users FK: role_id has an unexpected target';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'f'
          AND c.conrelid = 'users'::regclass
          AND a.attname = 'role_id'
          AND c.confrelid = 'roles'::regclass
    ) THEN
        ALTER TABLE users
            ADD CONSTRAINT fk_users_role
            FOREIGN KEY (role_id) REFERENCES roles(id);
    END IF;
END $$;

INSERT INTO roles (role_name, description)
VALUES
    ('Admin', 'Full system administration access'),
    ('Doctor', 'Clinical and queue management access'),
    ('Triage Staff', 'Patient intake and AI triage suggestion access'),
    ('Receptionist', 'Limited patient registration and demographic access')
ON CONFLICT (role_name) DO NOTHING;

CREATE INDEX IF NOT EXISTS idx_users_username
    ON users (username);
CREATE INDEX IF NOT EXISTS idx_users_role_id
    ON users (role_id);
CREATE INDEX IF NOT EXISTS idx_users_is_active
    ON users (is_active);

DO $$
DECLARE
    missing text;
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_name = 'audit_log'
    ) THEN
        RAISE EXCEPTION 'Incompatible database: required audit_log table is missing';
    END IF;

    SELECT string_agg(expected.column_name, ', ')
    INTO missing
    FROM (
        VALUES ('id'), ('patient_id'), ('action'), ('old_priority'),
               ('new_priority'), ('performed_at'), ('notes')
    ) AS expected(column_name)
    WHERE NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'audit_log'
          AND column_name = expected.column_name
    );
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'Incompatible audit_log table: missing required columns: %', missing;
    END IF;
END $$;

ALTER TABLE audit_log
    ADD COLUMN IF NOT EXISTS user_id UUID;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'audit_log'
          AND column_name = 'user_id'
          AND data_type <> 'uuid'
    ) THEN
        RAISE EXCEPTION 'Incompatible audit_log.user_id: expected UUID';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'f'
          AND c.conrelid = 'audit_log'::regclass
          AND a.attname = 'user_id'
          AND c.confrelid <> 'users'::regclass
    ) THEN
        RAISE EXCEPTION 'Incompatible audit_log FK: user_id has an unexpected target';
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_attribute a
          ON a.attrelid = c.conrelid
         AND a.attnum = ANY(c.conkey)
        WHERE c.contype = 'f'
          AND c.conrelid = 'audit_log'::regclass
          AND a.attname = 'user_id'
          AND c.confrelid = 'users'::regclass
    ) THEN
        ALTER TABLE audit_log
            ADD CONSTRAINT fk_audit_log_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_audit_log_user_id
    ON audit_log (user_id);
CREATE INDEX IF NOT EXISTS idx_audit_log_performed_at
    ON audit_log (performed_at);
