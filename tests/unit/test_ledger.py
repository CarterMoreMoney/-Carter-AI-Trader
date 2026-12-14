from __future__ import annotations

import random
from dataclasses import replace
from decimal import Decimal as D

import pytest

from carter.audit.log import AuditWriter, InMemoryAuditStore, verify_chain
from carter.broker.models import OrderRequest, Side
from carter.broker.simulated import SimulatedBroker
from carter.broker.specs import PLACEHOLDER_SPECS
from carter.ledger.ledger import VirtualLedger
from carter.ledger.models import Book, EntryType, InMemoryLedgerStore, LedgerError
from tests.support import ManualClock

CARTER = 7001
MANUAL = 0  # trades placed by hand in the terminal have magic 0


class Rig:
    def __init__(self, demo_balance: str = "10000.00", commission: str = "0") -> None:
        self.clock = ManualClock()
        self.broker = SimulatedBroker(PLACEHOLDER_SPECS, balance=D(demo_balance), clock=self.clock,
                                      commission_per_lot_per_side=D(commission))
        self.broker.set_tick("EURUSD", D("1.10000"), D("1.10010"))
        self.broker.set_tick("USDJPY", D("150.000"), D("150.015"))
        self.audit = InMemoryAuditStore()
        self.ledger = VirtualLedger(InMemoryLedgerStore(), AuditWriter(self.audit, self.clock),
                                    [CARTER], self.clock)
        self.clock.advance(seconds=1)
        self.info = self.ledger.open(capital=D("100"),
                                     broker_balance=self.broker.account_info().balance, by="admin")
        self.clock.advance(seconds=1)

    def trade(self, side: Side = Side.BUY, volume: str = "0.01", magic: int = CARTER,
              symbol: str = "EURUSD") -> int:
        if magic == MANUAL:
            r = self.broker.manual_trade(symbol, side, D(volume))
            assert r.ok, r
            self.clock.advance(seconds=1)
            return r.position  # type: ignore[return-value]
        tick = self.broker.tick(symbol)
        pip = D("0.0001") if symbol == "EURUSD" else D("0.01")
        sl = tick.bid - 5 * pip if side is Side.BUY else tick.ask + 5 * pip
        r = self.broker.order_send(OrderRequest(symbol, side, D(volume), sl, None, magic, "t"))
        assert r.ok, r
        self.clock.advance(seconds=1)
        return r.position  # type: ignore[return-value]

    def sync(self) -> None:
        start = self.info.opened_at.replace(year=2000)
        self.ledger.post_deals(self.broker.history_deals(start, self.clock.now.replace(year=2100)))

    def reconcile(self):  # type: ignore[no-untyped-def]
        start = self.info.opened_at.replace(year=2000)
        return self.ledger.reconcile(
            self.broker.history_deals(start, self.clock.now.replace(year=2100)),
            self.broker.account_info().balance)


def test_opening_balances() -> None:
    r = Rig()
    assert r.ledger.balance(Book.CARTER) == D("100.0000")
    assert r.ledger.balance(Book.BROKER) == D("10000.00")
    assert r.reconcile().ok


def test_carter_trades_move_the_carter_book_and_everything_reconciles() -> None:
    r = Rig(commission="3.00")
    pos = r.trade()
    r.broker.set_tick("EURUSD", D("1.09950"), D("1.09960"))  # stop hit: 6 pips from 1.10010
    manual = r.trade(magic=MANUAL, volume="0.10")
    r.broker.accrue_swap(manual, D("-0.15"))
    r.broker.close_position(manual)
    r.broker.deposit(D("250"))
    r.broker.withdraw(D("40"))
    r.broker.add_credit(D("5"))
    r.sync()
    report = r.reconcile()
    assert report.ok, report.issues
    # Carter: -0.60 loss, -0.03 commission in and -0.03 out on 0.01 lots
    assert r.ledger.balance(Book.CARTER) == D("100") - D("0.60") - D("0.06")
    assert r.broker.positions() == []
    assert r.ledger.balance(Book.BROKER).quantize(D("0.01")) == r.broker.account_info().balance
    assert pos > 0


def test_deposits_and_withdrawals_never_touch_the_risk_base() -> None:
    r = Rig()
    r.broker.deposit(D("5000"))
    r.broker.withdraw(D("9000"))
    r.sync()
    assert r.ledger.balance(Book.CARTER) == D("100.0000")
    entries = [e.entry_type for e in r.ledger._store.entries(r.info.id) if e.book is Book.BROKER]
    assert EntryType.DEPOSIT in entries and EntryType.WITHDRAWAL in entries
    assert r.reconcile().ok


def test_posting_is_idempotent() -> None:
    r = Rig()
    r.trade()
    r.sync()
    first = len(r.ledger._store.entries(r.info.id))
    r.sync()
    assert len(r.ledger._store.entries(r.info.id)) == first


def test_risk_budget_follows_the_ledger() -> None:
    r = Rig()
    r.ledger.capital_adjustment(D("-5"), by="admin", reason="simulate a $5 drawdown")
    assert r.ledger.risk_budget([], D("10000"), D("0.005")) == D("0.4750")
    # A floating loss lowers the budget immediately.
    r.trade()
    r.broker.set_tick("EURUSD", D("1.09980"), D("1.09990"))  # -0.30 floating
    positions = r.broker.positions()
    assert r.ledger.carter_equity(positions) == D("94.70")
    assert r.ledger.risk_budget(positions, D("10000"), D("0.005")) == D("0.4735")
    # If the real account held less than the ledger, the smaller figure wins.
    assert r.ledger.risk_budget(positions, D("60"), D("0.005")) == D("0.3000")
    # Manual positions are ignored by the Carter book.
    manual = replace(positions[0], magic=MANUAL, profit=D("-50"))
    assert r.ledger.carter_equity([manual]) == D("95.0000")


def test_reconciliation_catches_a_missing_deal() -> None:
    r = Rig()
    r.trade()
    r.sync()
    r.broker.deposit(D("1"))  # not yet posted
    report = r.reconcile()
    assert not report.ok
    assert any("not in the ledger" in i for i in report.issues)
    assert any("does not match MT5 balance" in i for i in report.issues)
    failed = [e for e in r.audit.events() if e.action == "ledger.reconciled"][-1]
    assert failed.details["alert"] is True


def test_reconciliation_catches_a_deal_missing_from_mt5_history() -> None:
    r = Rig()
    r.trade()
    r.sync()
    start = r.info.opened_at.replace(year=2000)
    history = r.broker.history_deals(start, r.clock.now.replace(year=2100))[:-1]
    report = r.ledger.reconcile(history, r.broker.account_info().balance)
    assert any("not in MT5 history" in i for i in report.issues)


def test_reconciliation_catches_a_wrong_carter_book() -> None:
    r = Rig()
    r.trade()
    r.broker.set_tick("EURUSD", D("1.09950"), D("1.09960"))
    r.sync()
    # The same deals judged with a different magic list: the Carter book no longer rebuilds.
    other = VirtualLedger(r.ledger._store, AuditWriter(r.audit, r.clock), [9999], r.clock)
    start = r.info.opened_at.replace(year=2000)
    report = other.reconcile(r.broker.history_deals(start, r.clock.now.replace(year=2100)),
                             r.broker.account_info().balance)
    assert any("does not match the rebuild" in i for i in report.issues)


def test_reversal_corrects_without_deleting() -> None:
    r = Rig()
    adj = r.ledger.capital_adjustment(D("25"), by="admin", reason="wrong amount entered")
    rev = r.ledger.reverse(adj.id, by="admin", reason="undo the wrong adjustment")  # type: ignore[arg-type]
    assert rev.amount == D("-25.0000")
    assert r.ledger.balance(Book.CARTER) == D("100.0000")
    assert len(r.ledger._store.entries(r.info.id)) == 4  # nothing removed
    with pytest.raises(LedgerError, match="already reversed"):
        r.ledger.reverse(adj.id, by="admin", reason="reverse it twice")  # type: ignore[arg-type]
    with pytest.raises(LedgerError, match="reason"):
        r.ledger.capital_adjustment(D("1"), by="admin", reason="")
    assert verify_chain(r.audit.events()).ok


def test_deals_before_the_ledger_opened_are_ignored() -> None:
    r = Rig()
    r.sync()
    broker_entries = [e for e in r.ledger._store.entries(r.info.id) if e.book is Book.BROKER]
    assert [e.entry_type for e in broker_entries] == [EntryType.OPENING_BALANCE]


@pytest.mark.parametrize("seed", range(25))
def test_random_activity_always_reconciles(seed: int) -> None:
    rng = random.Random(seed)
    r = Rig(commission=rng.choice(["0", "3.50"]))
    price = D("1.10000")
    for _ in range(60):
        action = rng.random()
        if action < 0.35:
            r.trade(side=rng.choice([Side.BUY, Side.SELL]),
                    magic=rng.choice([CARTER, CARTER, MANUAL]),
                    volume=rng.choice(["0.01", "0.02", "0.05"]))
        elif action < 0.65:
            price += D(rng.randint(-12, 12)) / D(100000)
            r.broker.set_tick("EURUSD", price, price + D("0.00010"))
        elif action < 0.75 and r.broker.positions():
            r.broker.accrue_swap(rng.choice(r.broker.positions()).ticket,
                                 D(rng.randint(-20, 5)) / 100)
        elif action < 0.85 and r.broker.positions():
            r.broker.close_position(rng.choice(r.broker.positions()).ticket)
        elif action < 0.93:
            r.broker.deposit(D(rng.randint(1, 500)))
        else:
            r.broker.withdraw(D(rng.randint(1, 50)))
        r.clock.advance(seconds=1)
        if rng.random() < 0.3:
            r.sync()
            report = r.reconcile()
            assert report.ok, report.issues
    r.sync()
    report = r.reconcile()
    assert report.ok, report.issues
    carter_deals = [d for d in r.broker.history_deals(r.info.opened_at,
                                                       r.clock.now.replace(year=2100))
                    if d.magic == CARTER]
    expected = D("100") + sum((d.profit + d.commission + d.swap for d in carter_deals), D("0"))
    assert r.ledger.balance(Book.CARTER) == expected
