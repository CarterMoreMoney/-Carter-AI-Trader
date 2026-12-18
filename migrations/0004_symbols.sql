-- 0004_symbols: approved instruments and the contract versions they were approved on.

CREATE TABLE symbols (
    canonical   text PRIMARY KEY CHECK (canonical ~ '^[A-Z]{6}$'),
    broker_name text NOT NULL UNIQUE CHECK (length(broker_name) BETWEEN 1 AND 64),
    status      text NOT NULL CHECK (status IN ('APPROVED', 'REJECTED', 'PAUSED')),
    spec_hash   char(64) NOT NULL CHECK (spec_hash ~ '^[0-9a-f]{64}$'),
    decided_by  text NOT NULL,
    decided_at  timestamptz NOT NULL,
    reason      text NOT NULL CHECK (length(trim(reason)) >= 5)
);

-- Every contract version ever seen, kept for comparison. Append-only.
CREATE TABLE symbol_specs (
    id          bigserial PRIMARY KEY,
    broker_name text NOT NULL,
    spec_hash   char(64) NOT NULL CHECK (spec_hash ~ '^[0-9a-f]{64}$'),
    spec        jsonb NOT NULL,
    captured_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (broker_name, spec_hash)
);

CREATE TRIGGER symbol_specs_no_update_delete BEFORE UPDATE OR DELETE ON symbol_specs
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER symbol_specs_no_truncate BEFORE TRUNCATE ON symbol_specs
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
