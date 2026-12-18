from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal as D

from carter.broker.models import Deal, Side
from carter.ledger.models import Book
from carter.sync.account import AccountSync, InMemorySnapshotStore
from tests.unit.test_ledger import CARTER, Rig


def test_sync_posts_and_reconciles_then_is_idempotent() -> None:
    r = Rig(commission="3.50")
    sync = AccountSync(r.broker, r.ledger, InMemorySnapshotStore(), r.clock)
    r.trade(Side.BUY)
    r.broker.set_tick("EURUSD", D("1.09950"), D("1.09960"))  # stop-out
    r.broker.deposit(D("100"))
    r.clock.advance(seconds=1)
    first = sync.sync()
    assert first.ok, first.report.issues
    assert first.deals_seen == 3 and first.entries_posted > 0
    second = sync.sync()
    assert second.ok and second.entries_posted == 0
    # Loss 0.60; commission $3.50/lot/side x 0.01 = $0.035, rounded to $0.04 per side
    assert r.ledger.balance(Book.CARTER) == D("100") - D("0.60") - D("0.08")


def test_snapshot_records_broker_and_ledger_views() -> None:
    r = Rig()
    store = InMemorySnapshotStore()
    sync = AccountSync(r.broker, r.ledger, store, r.clock)
    r.trade(Side.BUY)
    r.broker.set_tick("EURUSD", D("1.09980"), D("1.09990"))  # -0.30 floating
    sync.sync()
    snap = sync.snapshot()
    assert snap.open_positions == 1 and snap.balance == D("10000.00")
    assert snap.ledger_balance == D("100.0000") and snap.ledger_equity == D("99.70")
    assert snap.margin_level is not None and store.latest() == snap


class DropsADeal:
    """A source whose history silently loses one deal: reconciliation must notice."""

    def __init__(self, inner, drop: int) -> None:  # type: ignore[no-untyped-def]
        self.inner, self.drop = inner, drop

    def account_info(self):  # type: ignore[no-untyped-def]
        return self.inner.account_info()

    def positions(self, symbol=None):  # type: ignore[no-untyped-def]
        return self.inner.positions(symbol)

    def history_deals(self, start: datetime, end: datetime) -> list[Deal]:
        return [d for d in self.inner.history_deals(start, end) if d.ticket != self.drop]


def test_missing_history_fails_reconciliation() -> None:
    r = Rig()
    r.trade(Side.BUY)
    r.broker.deposit(D("50"))
    deposit = r.broker._deals[-1].ticket
    result = AccountSync(DropsADeal(r.broker, deposit), r.ledger, InMemorySnapshotStore(),
                         r.clock).sync()
    assert not result.ok
    assert any("does not match MT5 balance" in i for i in result.report.issues)


class CountingSource(DropsADeal):
    def __init__(self, inner) -> None:  # type: ignore[no-untyped-def]
        super().__init__(inner, drop=-1)
        self.windows: list[tuple[datetime, datetime]] = []

    def history_deals(self, start: datetime, end: datetime) -> list[Deal]:
        self.windows.append((start, end))
        return super().history_deals(start, end)


def test_long_history_is_fetched_in_chunks_the_gateway_accepts() -> None:
    r = Rig()
    r.clock.advance(days=400)
    r.trade(Side.BUY, magic=CARTER)
    src = CountingSource(r.broker)
    result = AccountSync(src, r.ledger, InMemorySnapshotStore(), r.clock).sync()
    assert result.ok
    assert len(src.windows) == 2
    assert all(hi - lo <= timedelta(days=360) for lo, hi in src.windows)
