from __future__ import annotations

import pytest

from carter.db.migrate import Psql
from tests.db.conftest import expect_refused

pytestmark = pytest.mark.db

ZERO = "0" * 64
H1 = "1" * 64
H2 = "2" * 64


def test_trading_state_defaults_are_safe(db: Psql) -> None:
    assert db.query("SELECT mode, autotrade_enabled, kill_switch FROM trading_state") == [
        ["SIMULATION", "f", "OFF"]
    ]


def test_database_refuses_live_mode(db: Psql) -> None:
    expect_refused(db, "UPDATE trading_state SET mode = 'LIVE'", "trading_state_mode_check")


def test_database_refuses_autotrade(db: Psql) -> None:
    expect_refused(
        db, "UPDATE trading_state SET autotrade_enabled = true", "autotrade_enabled_check"
    )


def test_single_trading_state_row(db: Psql) -> None:
    expect_refused(db, "INSERT INTO trading_state (id) VALUES (2)", "trading_state_id_check")


def test_users_require_scrypt_hash_and_lowercase_email(db: Psql) -> None:
    expect_refused(
        db,
        "INSERT INTO users (email, password_hash) VALUES ('A@b.com', 'scrypt$x')",
        "users_email_check",
    )
    expect_refused(
        db,
        "INSERT INTO users (email, password_hash) VALUES ('a@b.com', 'plaintext')",
        "users_password_hash_check",
    )


def _audit(seq: int, prev: str, hsh: str) -> str:
    return (
        "INSERT INTO audit_log (seq, ts, actor_type, actor_id, action, entity, prev_hash, hash) "
        f"VALUES ({seq}, now(), 'system', 'test', 'test.event', 'test', '{prev}', '{hsh}')"
    )


def test_audit_log_enforces_linkage(db: Psql) -> None:
    expect_refused(db, _audit(2, ZERO, H1), "first entry")
    db.query(_audit(1, ZERO, H1))
    expect_refused(db, _audit(2, ZERO, H2), "does not link")
    expect_refused(db, _audit(3, H1, H2), "does not link")
    db.query(_audit(2, H1, H2))
    assert db.query("SELECT count(*) FROM audit_log") == [["2"]]


def test_audit_log_is_append_only(db: Psql) -> None:
    db.query(_audit(1, ZERO, H1))
    expect_refused(db, "UPDATE audit_log SET actor_id = 'x'", "append-only")
    expect_refused(db, "DELETE FROM audit_log", "append-only")
    expect_refused(db, "TRUNCATE audit_log", "append-only")


def _open_ledger(db: Psql) -> str:
    rows = db.query(
        "INSERT INTO ledgers (name, opening_capital) VALUES ('test', 100) RETURNING id"
    )
    return rows[0][0]


def _entry(ledger: str, book: str, kind: str, amount: str, ticket: str = "NULL",
           extra_cols: str = "", extra_vals: str = "") -> str:
    return (
        "INSERT INTO ledger_entries (ledger_id, book, entry_type, amount, currency, "
        f"mt5_deal_ticket, occurred_at, created_by{extra_cols}) VALUES ('{ledger}', '{book}', "
        f"'{kind}', {amount}, 'USD', {ticket}, now(), 'test'{extra_vals}) RETURNING id"
    )


def test_ledger_entries_are_append_only(db: Psql) -> None:
    ledger = _open_ledger(db)
    db.query(_entry(ledger, "CARTER", "OPENING_BALANCE", "100"))
    expect_refused(db, "UPDATE ledger_entries SET amount = 1000", "append-only")
    expect_refused(db, "DELETE FROM ledger_entries", "append-only")
    expect_refused(db, "TRUNCATE ledger_entries", "append-only")


def test_ledger_deal_components_post_once(db: Psql) -> None:
    ledger = _open_ledger(db)
    db.query(_entry(ledger, "CARTER", "REALISED_PNL", "-0.48", "555"))
    expect_refused(
        db, _entry(ledger, "CARTER", "REALISED_PNL", "-0.48", "555"), "ledger_entries_deal_once"
    )
    db.query(_entry(ledger, "CARTER", "COMMISSION", "-0.05", "555"))  # other component is fine


def test_ledger_book_rules(db: Psql) -> None:
    ledger = _open_ledger(db)
    expect_refused(db, _entry(ledger, "CARTER", "DEPOSIT", "50", "1"), "ledger_entries_check")
    expect_refused(db, _entry(ledger, "BROKER", "DEPOSIT", "-50", "1"), "ledger_entries_check")
    expect_refused(db, _entry(ledger, "BROKER", "WITHDRAWAL", "50", "1"), "ledger_entries_check")
    expect_refused(db, _entry(ledger, "CARTER", "REALISED_PNL", "1"), "ledger_entries_check")
    expect_refused(
        db, _entry(ledger, "CARTER", "CAPITAL_ADJUSTMENT", "10"), "ledger_entries_check"
    )
    db.query(
        _entry(ledger, "CARTER", "CAPITAL_ADJUSTMENT", "10", extra_cols=", reason",
               extra_vals=", 'approved top-up'")
    )


def test_ledger_reversal_must_negate_original(db: Psql) -> None:
    ledger = _open_ledger(db)
    original = db.query(_entry(ledger, "CARTER", "REALISED_PNL", "-0.50", "9"))[0][0]
    cols = ", reason, reverses_entry_id"
    expect_refused(
        db,
        _entry(ledger, "CARTER", "REVERSAL", "0.40", extra_cols=cols,
               extra_vals=f", 'wrong amount', {original}"),
        "exactly negate",
    )
    db.query(
        _entry(ledger, "CARTER", "REVERSAL", "0.50", extra_cols=cols,
               extra_vals=f", 'duplicate import', {original}")
    )
    expect_refused(
        db,
        _entry(ledger, "CARTER", "REVERSAL", "0.50", extra_cols=cols,
               extra_vals=f", 'second reversal', {original}"),
        "reverses_entry_id_key",
    )


def test_only_one_open_ledger_and_closed_ledgers_are_frozen(db: Psql) -> None:
    ledger = _open_ledger(db)
    expect_refused(
        db, "INSERT INTO ledgers (name, opening_capital) VALUES ('second', 100)", "ledgers_one_open"
    )
    expect_refused(db, f"UPDATE ledgers SET opening_capital = 500 WHERE id = '{ledger}'",
                   "only closing")
    db.query(f"UPDATE ledgers SET status = 'CLOSED', closed_at = now() WHERE id = '{ledger}'")
    expect_refused(db, _entry(ledger, "CARTER", "OPENING_BALANCE", "100"), "is closed")
    expect_refused(db, f"DELETE FROM ledgers WHERE id = '{ledger}'", "cannot be deleted")


def test_ledger_entries_must_use_the_ledger_currency(db: Psql) -> None:
    ledger = _open_ledger(db)  # a USD ledger
    eur = _entry(ledger, "CARTER", "OPENING_BALANCE", "100").replace("'USD'", "'EUR'")
    expect_refused(db, eur, "does not match ledger currency")
    db.query(_entry(ledger, "CARTER", "OPENING_BALANCE", "100"))  # USD is accepted
