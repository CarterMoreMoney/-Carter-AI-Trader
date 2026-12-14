-- 0002_virtual_ledger: the $100 virtual ledger with a Carter book and a broker book.
-- Entries are append-only. A correction is a new REVERSAL entry pointing at the
-- original; nothing is ever edited or deleted.

CREATE TABLE ledgers (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name            text NOT NULL,
    opening_capital numeric(18, 4) NOT NULL CHECK (opening_capital > 0),
    currency        char(3) NOT NULL DEFAULT 'USD' CHECK (currency ~ '^[A-Z]{3}$'),
    status          text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    opened_at       timestamptz NOT NULL DEFAULT now(),
    closed_at       timestamptz,
    CHECK ((status = 'CLOSED') = (closed_at IS NOT NULL))
);

-- Only one ledger may be open at a time.
CREATE UNIQUE INDEX ledgers_one_open ON ledgers ((status)) WHERE status = 'OPEN';

CREATE FUNCTION ledgers_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'ledgers: rows cannot be deleted';
    END IF;
    IF NEW.id <> OLD.id OR NEW.name <> OLD.name OR NEW.opening_capital <> OLD.opening_capital
       OR NEW.currency <> OLD.currency OR NEW.opened_at <> OLD.opened_at
       OR OLD.status <> 'OPEN' THEN
        RAISE EXCEPTION 'ledgers: only closing an open ledger is allowed';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER ledgers_guard BEFORE UPDATE OR DELETE ON ledgers
    FOR EACH ROW EXECUTE FUNCTION ledgers_guard();

CREATE TABLE ledger_entries (
    id                bigserial PRIMARY KEY,
    ledger_id         uuid NOT NULL REFERENCES ledgers (id),
    book              text NOT NULL CHECK (book IN ('CARTER', 'BROKER')),
    entry_type        text NOT NULL,
    amount            numeric(18, 4) NOT NULL,
    currency          char(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    mt5_deal_ticket   bigint,
    position_id       bigint,
    magic             bigint,
    occurred_at       timestamptz NOT NULL,
    recorded_at       timestamptz NOT NULL DEFAULT now(),
    created_by        text NOT NULL,
    reason            text,
    reverses_entry_id bigint UNIQUE REFERENCES ledger_entries (id),

    CHECK (
        (book = 'CARTER' AND entry_type IN (
            'OPENING_BALANCE', 'REALISED_PNL', 'COMMISSION', 'SWAP', 'FEE',
            'CAPITAL_ADJUSTMENT', 'REVERSAL'))
        OR
        (book = 'BROKER' AND entry_type IN (
            'OPENING_BALANCE', 'TRADE_PNL', 'COMMISSION', 'SWAP', 'FEE',
            'DEPOSIT', 'WITHDRAWAL', 'CREDIT', 'OTHER_BALANCE', 'REVERSAL'))
    ),
    CHECK (entry_type <> 'DEPOSIT' OR amount > 0),
    CHECK (entry_type <> 'WITHDRAWAL' OR amount < 0),
    CHECK (entry_type <> 'OPENING_BALANCE' OR amount >= 0),
    CHECK ((entry_type = 'REVERSAL') = (reverses_entry_id IS NOT NULL)),
    CHECK (entry_type NOT IN ('REVERSAL', 'CAPITAL_ADJUSTMENT')
           OR (reason IS NOT NULL AND length(trim(reason)) >= 5)),
    CHECK (entry_type NOT IN ('REALISED_PNL', 'TRADE_PNL', 'COMMISSION', 'SWAP', 'FEE',
                              'DEPOSIT', 'WITHDRAWAL', 'CREDIT', 'OTHER_BALANCE')
           OR mt5_deal_ticket IS NOT NULL)
);

-- A deal component can be posted only once per book.
CREATE UNIQUE INDEX ledger_entries_deal_once
    ON ledger_entries (ledger_id, book, mt5_deal_ticket, entry_type)
    WHERE mt5_deal_ticket IS NOT NULL AND entry_type <> 'REVERSAL';

-- One opening balance per book.
CREATE UNIQUE INDEX ledger_entries_one_opening
    ON ledger_entries (ledger_id, book) WHERE entry_type = 'OPENING_BALANCE';

CREATE INDEX ledger_entries_ledger_book ON ledger_entries (ledger_id, book);

CREATE FUNCTION ledger_entries_check_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    original ledger_entries%ROWTYPE;
    ledger_status text;
BEGIN
    SELECT status INTO ledger_status FROM ledgers WHERE id = NEW.ledger_id;
    IF ledger_status <> 'OPEN' THEN
        RAISE EXCEPTION 'ledger_entries: ledger % is closed', NEW.ledger_id;
    END IF;
    IF NEW.entry_type = 'REVERSAL' THEN
        SELECT * INTO original FROM ledger_entries WHERE id = NEW.reverses_entry_id;
        IF original.ledger_id <> NEW.ledger_id OR original.book <> NEW.book
           OR NEW.amount <> -original.amount OR original.entry_type = 'REVERSAL' THEN
            RAISE EXCEPTION 'ledger_entries: a reversal must exactly negate one non-reversal entry in the same book';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER ledger_entries_check BEFORE INSERT ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_entries_check_insert();
CREATE TRIGGER ledger_entries_no_update_delete BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION forbid_change();
CREATE TRIGGER ledger_entries_no_truncate BEFORE TRUNCATE ON ledger_entries
    FOR EACH STATEMENT EXECUTE FUNCTION forbid_change();
