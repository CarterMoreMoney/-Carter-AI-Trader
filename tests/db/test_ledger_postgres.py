"""The ledger's entries stored in real PostgreSQL reconcile to the cent.

Runs through psql (no Python driver needed): the simulated broker produces
deals with commissions, swaps and realised P&L; the ledger turns them into
entries; the entries are written into PostgreSQL under the real schema rules;
and the totals PostgreSQL computes must match the broker and the deals.
"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from carter.broker.models import OrderRequest, Side
from carter.db.migrate import MigrationError, Psql
from carter.ledger.models import Book, EntryType, LedgerEntry
from tests.unit.test_ledger import CARTER, MANUAL, Rig

pytestmark = pytest.mark.db


def _lit(v: object) -> str:
    if v is None:
        return "NULL"
    return "'" + str(v).replace("'", "''") + "'"


def _insert(db: Psql, e: LedgerEntry, reverses_db_id: str | None = None) -> str:
    rows = db.query(
        "INSERT INTO ledger_entries (ledger_id, book, entry_type, amount, currency, occurred_at, "
        "created_by, mt5_deal_ticket, position_id, magic, reason, reverses_entry_id) VALUES ("
        + ", ".join(_lit(x) for x in (
            e.ledger_id, e.book.value, e.entry_type.value, e.amount, e.currency,
            e.occurred_at.isoformat(), e.created_by, e.mt5_deal_ticket, e.position_id, e.magic,
            e.reason, reverses_db_id))
        + ") RETURNING id"
    )
    return rows[0][0]


def _sum(db: Psql, where: str) -> D:
    return D(db.query(f"SELECT coalesce(sum(amount), 0) FROM ledger_entries WHERE {where}")[0][0])


def _scenario() -> Rig:
    r = Rig(commission="3.50")
    b = r.broker
    # Carter trade 1: stopped out (realised loss)
    r.trade(Side.BUY)
    b.set_tick("EURUSD", D("1.09950"), D("1.09960"))
    r.clock.advance(seconds=1)
    # Carter trade 2: take-profit hit (realised gain)
    tick = b.tick("EURUSD")
    b.order_send(OrderRequest("EURUSD", Side.SELL, D("0.02"), tick.ask + D("0.00050"),
                              tick.bid - D("0.00060"), CARTER, "t2"))
    r.clock.advance(seconds=1)
    b.set_tick("EURUSD", D("1.09880"), D("1.09890"))
    r.clock.advance(seconds=1)
    # Carter trade 3: held with swap, closed by the system
    pos = r.trade(Side.BUY, volume="0.03")
    b.accrue_swap(pos, D("-0.21"))
    b.accrue_swap(pos, D("-0.21"))
    b.set_tick("EURUSD", D("1.09930"), D("1.09940"))
    b.close_position(pos)
    r.clock.advance(seconds=1)
    # A manual trade with swap, plus deposit, withdrawal and broker credit
    manual = r.trade(Side.SELL, volume="0.10", magic=MANUAL)
    b.accrue_swap(manual, D("-0.55"))
    b.set_tick("EURUSD", D("1.09900"), D("1.09910"))
    b.close_position(manual)
    b.deposit(D("300"))
    b.withdraw(D("75"))
    b.add_credit(D("20"))
    r.clock.advance(seconds=1)
    r.sync()
    return r


def test_ledger_reconciles_in_postgres_with_commission_swap_and_pnl(db: Psql) -> None:
    r = _scenario()
    report = r.reconcile()
    assert report.ok, report.issues

    info = r.info
    db.query(
        "INSERT INTO ledgers (id, name, opening_capital, currency, opened_at) VALUES ("
        f"'{info.id}', {_lit(info.name)}, {info.opening_capital}, 'USD', '{info.opened_at.isoformat()}')"
    )
    entries = r.ledger._store.entries(info.id)
    for e in entries:
        _insert(db, e)
    assert db.query("SELECT count(*) FROM ledger_entries") == [[str(len(entries))]]

    deals = [d for d in r.broker.history_deals(info.opened_at, r.clock.now.replace(year=2100))]
    carter = [d for d in deals if d.magic == CARTER]
    # Each component of Carter's deals, as PostgreSQL sums it
    assert _sum(db, "book='CARTER' AND entry_type='REALISED_PNL'") == sum(d.profit for d in carter)
    assert _sum(db, "book='CARTER' AND entry_type='COMMISSION'") == sum(d.commission for d in carter)
    assert _sum(db, "book='CARTER' AND entry_type='SWAP'") == sum(d.swap for d in carter)
    assert sum(d.commission for d in carter) < 0 and sum(d.swap for d in carter) == D("-0.42")
    assert any(d.profit > 0 for d in carter) and any(d.profit < 0 for d in carter)
    # Carter book total and broker book total
    carter_total = D("100") + sum((d.profit + d.commission + d.swap for d in carter), D("0"))
    assert _sum(db, "book='CARTER'") == carter_total
    broker_total = _sum(db, "book='BROKER' AND entry_type <> 'CREDIT'")
    assert broker_total.quantize(D("0.01")) == r.broker.account_info().balance
    # Deposits and withdrawals are in the broker book only
    assert _sum(db, "entry_type='DEPOSIT'") == D("300") and _sum(db, "entry_type='WITHDRAWAL'") == D("-75")
    assert _sum(db, "book='CARTER' AND entry_type IN ('DEPOSIT','WITHDRAWAL','CREDIT')") == 0
    # Every MT5 deal appears exactly once as a primary broker entry
    dup = db.query(
        "SELECT count(*) FROM (SELECT mt5_deal_ticket FROM ledger_entries WHERE book='BROKER' "
        "AND entry_type IN ('TRADE_PNL','DEPOSIT','WITHDRAWAL','CREDIT','OTHER_BALANCE') "
        "GROUP BY mt5_deal_ticket HAVING count(*) <> 1) x"
    )
    assert dup == [["0"]]
    posted = {int(t[0]) for t in db.query(
        "SELECT DISTINCT mt5_deal_ticket FROM ledger_entries WHERE mt5_deal_ticket IS NOT NULL")}
    assert posted == {d.ticket for d in deals}


def test_postgres_refuses_double_posting_and_bad_corrections(db: Psql) -> None:
    r = _scenario()
    info = r.info
    db.query(
        "INSERT INTO ledgers (id, name, opening_capital, currency, opened_at) VALUES ("
        f"'{info.id}', 'x', 100, 'USD', '{info.opened_at.isoformat()}')"
    )
    entries = r.ledger._store.entries(info.id)
    ids = [_insert(db, e) for e in entries]
    before = _sum(db, "book='CARTER'")
    pnl = next(e for e in entries if e.book is Book.CARTER and e.entry_type is EntryType.REALISED_PNL)
    with pytest.raises(MigrationError, match="ledger_entries_deal_once"):
        _insert(db, pnl)  # the same deal component again
    target = ids[entries.index(pnl)]
    wrong = LedgerEntry(info.id, Book.CARTER, EntryType.REVERSAL, -pnl.amount + D("0.01"), "USD",
                        pnl.occurred_at, "admin", reason="wrong reversal amount")
    with pytest.raises(MigrationError, match="exactly negate"):
        _insert(db, wrong, target)
    right = LedgerEntry(info.id, Book.CARTER, EntryType.REVERSAL, -pnl.amount, "USD",
                        pnl.occurred_at, "admin", reason="correcting a test posting")
    _insert(db, right, target)
    assert _sum(db, "book='CARTER'") == before - pnl.amount
    with pytest.raises(MigrationError, match="append-only"):
        db.query(f"UPDATE ledger_entries SET amount = 0 WHERE id = {target}")
    with pytest.raises(MigrationError, match="append-only"):
        db.query(f"DELETE FROM ledger_entries WHERE id = {target}")
