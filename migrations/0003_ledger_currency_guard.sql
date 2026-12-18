-- 0003_ledger_currency_guard: every ledger entry must use its ledger's currency,
-- so amounts in different currencies can never be mixed into one total.
-- Replaces the insert check from 0002 with the same rules plus the currency check.

CREATE OR REPLACE FUNCTION ledger_entries_check_insert() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    original ledger_entries%ROWTYPE;
    ledger_status text;
    ledger_currency char(3);
BEGIN
    SELECT status, currency INTO ledger_status, ledger_currency
    FROM ledgers WHERE id = NEW.ledger_id;
    IF ledger_status <> 'OPEN' THEN
        RAISE EXCEPTION 'ledger_entries: ledger % is closed', NEW.ledger_id;
    END IF;
    IF NEW.currency <> ledger_currency THEN
        RAISE EXCEPTION 'ledger_entries: entry currency % does not match ledger currency %',
            NEW.currency, ledger_currency;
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
