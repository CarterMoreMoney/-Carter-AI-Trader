-- 0005_account_snapshots: the broker account and the ledger, recorded every minute.
-- Append-only: these are the history the drawdown and performance reports use.

CREATE TABLE account_snapshots (
    id             bigserial PRIMARY KEY,
    ts             timestamptz NOT NULL,
    login          bigint NOT NULL,
    server         text NOT NULL,
    balance        numeric(18, 2) NOT NULL,
    credit         numeric(18, 2) NOT NULL,
    equity         numeric(18, 2) NOT NULL,
    margin         numeric(18, 2) NOT NULL CHECK (margin >= 0),
    free_margin    numeric(18, 2) NOT NULL,
    margin_level   numeric(18, 2),
    open_positions integer NOT NULL CHECK (open_positions >= 0),
    ledger_balance numeric(18, 4) NOT NULL,
    ledger_equity  numeric(18, 4) NOT NULL,
    CHECK ((margin = 0) = (margin_level IS NULL))
);

CREATE INDEX account_snapshots_ts ON account_snapshots (ts);

CREATE TRIGGER account_snapshots_no_update_delete BEFORE UPDATE OR DELETE ON account_snapshots
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER account_snapshots_no_truncate BEFORE TRUNCATE ON account_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
