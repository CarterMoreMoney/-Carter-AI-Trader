-- 0001_foundation: users, roles, sessions, trading state, audit log.
-- Applied once by carter.db.migrate; never edit after it has been applied.

-- Users and roles -------------------------------------------------------------

CREATE TABLE roles (
    id   smallint PRIMARY KEY,
    name text NOT NULL UNIQUE CHECK (name IN ('viewer', 'trader', 'admin'))
);

INSERT INTO roles (id, name) VALUES (1, 'viewer'), (2, 'trader'), (3, 'admin');

CREATE TABLE users (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email            text NOT NULL CHECK (email = lower(email) AND position('@' IN email) > 1),
    password_hash    text NOT NULL CHECK (password_hash LIKE 'scrypt$%'),
    totp_secret_enc  bytea,
    totp_last_step   bigint,
    is_active        boolean NOT NULL DEFAULT true,
    failed_logins    integer NOT NULL DEFAULT 0 CHECK (failed_logins >= 0),
    failed_totp      integer NOT NULL DEFAULT 0 CHECK (failed_totp >= 0),
    locked_until     timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX users_email_key ON users (email);

CREATE TABLE user_roles (
    user_id uuid     NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role_id smallint NOT NULL REFERENCES roles (id),
    PRIMARY KEY (user_id, role_id)
);

CREATE TABLE refresh_tokens (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    family_id   uuid NOT NULL,
    token_hash  bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    device      text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz,
    replaced_by uuid REFERENCES refresh_tokens (id),
    CHECK (expires_at > created_at)
);

CREATE INDEX refresh_tokens_family_idx ON refresh_tokens (family_id);

-- Trading state: one row. LIVE and automated trading are refused by the
-- database itself in this release; a later reviewed migration must change it.

CREATE TABLE trading_state (
    id                smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    mode              text NOT NULL DEFAULT 'SIMULATION' CHECK (mode IN ('SIMULATION', 'DEMO')),
    autotrade_enabled boolean NOT NULL DEFAULT false CHECK (autotrade_enabled = false),
    kill_switch       text NOT NULL DEFAULT 'OFF' CHECK (kill_switch IN ('OFF', 'HALT', 'FLATTEN')),
    reason            text,
    changed_by        text NOT NULL DEFAULT 'system',
    changed_at        timestamptz NOT NULL DEFAULT now()
);

INSERT INTO trading_state (id) VALUES (1);

-- Audit log: append-only, hash-chained ------------------------------------------
-- The application computes each row's SHA-256 hash over its canonical content
-- and the previous hash. The database enforces order and linkage and forbids
-- any change or removal, so a gap, edit or deletion is impossible or detectable.

CREATE TABLE audit_log (
    seq        bigint PRIMARY KEY CHECK (seq >= 1),
    ts         timestamptz NOT NULL,
    actor_type text NOT NULL CHECK (actor_type IN ('user', 'engine', 'system')),
    actor_id   text NOT NULL,
    action     text NOT NULL CHECK (action ~ '^[a-z][a-z0-9_.]*$'),
    entity     text NOT NULL,
    entity_id  text,
    details    jsonb NOT NULL DEFAULT '{}'::jsonb,
    prev_hash  char(64) NOT NULL CHECK (prev_hash ~ '^[0-9a-f]{64}$'),
    hash       char(64) NOT NULL UNIQUE CHECK (hash ~ '^[0-9a-f]{64}$')
);

CREATE FUNCTION audit_log_check_link() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    last_seq  bigint;
    last_hash char(64);
BEGIN
    -- Serialise writers so two inserts cannot both claim the same position.
    PERFORM pg_advisory_xact_lock(hashtext('carter.audit_log'));
    SELECT seq, hash INTO last_seq, last_hash FROM audit_log ORDER BY seq DESC LIMIT 1;
    IF last_seq IS NULL THEN
        IF NEW.seq <> 1 OR NEW.prev_hash <> repeat('0', 64) THEN
            RAISE EXCEPTION 'audit_log: first entry must have seq 1 and the zero hash';
        END IF;
    ELSIF NEW.seq <> last_seq + 1 OR NEW.prev_hash <> last_hash THEN
        RAISE EXCEPTION 'audit_log: entry % does not link to entry %', NEW.seq, last_seq;
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION forbid_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '%: rows are append-only (% refused)', TG_TABLE_NAME, TG_OP;
END;
$$;

CREATE TRIGGER audit_log_link BEFORE INSERT ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_check_link();
CREATE TRIGGER audit_log_no_update_delete BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
