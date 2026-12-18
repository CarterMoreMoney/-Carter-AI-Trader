"""Keep Carter's records in step with the broker: account snapshots and the ledger.

``AccountSync.snapshot`` records balance, equity and margin (and the ledger's
view) every minute. ``AccountSync.sync`` posts new MT5 deals into the virtual
ledger and reconciles both books against MT5 history and the account balance.
A failed reconciliation is returned (and audited with an alert by the ledger);
the engine must not trade until it passes.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from carter.broker.models import AccountInfo, Deal, Position
from carter.ledger.ledger import ReconciliationReport, VirtualLedger
from carter.ledger.models import Book

HISTORY_CHUNK = timedelta(days=360)  # the gateway serves at most 370 days per request


class AccountSource(Protocol):
    def account_info(self) -> AccountInfo: ...
    def positions(self, symbol: str | None = None) -> list[Position]: ...
    def history_deals(self, start: datetime, end: datetime) -> list[Deal]: ...


@dataclass(frozen=True)
class AccountSnapshot:
    ts: datetime
    login: int
    server: str
    balance: Decimal
    credit: Decimal
    equity: Decimal
    margin: Decimal
    free_margin: Decimal
    margin_level: Decimal | None
    open_positions: int
    ledger_balance: Decimal
    ledger_equity: Decimal


@dataclass(frozen=True)
class SyncResult:
    deals_seen: int
    entries_posted: int
    report: ReconciliationReport

    @property
    def ok(self) -> bool:
        return self.report.ok


class SnapshotStore(Protocol):
    def add(self, snapshot: AccountSnapshot) -> None: ...
    def latest(self) -> AccountSnapshot | None: ...


class InMemorySnapshotStore:
    def __init__(self) -> None:
        self._rows: list[AccountSnapshot] = []
        self._lock = threading.Lock()

    def add(self, snapshot: AccountSnapshot) -> None:
        with self._lock:
            self._rows.append(snapshot)

    def latest(self) -> AccountSnapshot | None:
        with self._lock:
            return self._rows[-1] if self._rows else None

    def all(self) -> list[AccountSnapshot]:
        with self._lock:
            return list(self._rows)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AccountSync:
    def __init__(self, source: AccountSource, ledger: VirtualLedger, snapshots: SnapshotStore,
                 clock: Callable[[], datetime] = _utcnow) -> None:
        self._source = source
        self._ledger = ledger
        self._snapshots = snapshots
        self._clock = clock

    def history(self, start: datetime, end: datetime) -> list[Deal]:
        """All deals in [start, end), fetched in chunks the gateway accepts."""
        deals: dict[int, Deal] = {}
        lo = start
        while lo < end:
            hi = min(lo + HISTORY_CHUNK, end)
            for d in self._source.history_deals(lo, hi):
                deals[d.ticket] = d
            lo = hi
        return sorted(deals.values(), key=lambda d: d.ticket)

    def snapshot(self) -> AccountSnapshot:
        account = self._source.account_info()
        positions = self._source.positions()
        snap = AccountSnapshot(
            ts=self._clock(), login=account.login, server=account.server,
            balance=account.balance, credit=account.credit, equity=account.equity,
            margin=account.margin, free_margin=account.free_margin,
            margin_level=account.margin_level, open_positions=len(positions),
            ledger_balance=self._ledger.balance(Book.CARTER),
            ledger_equity=self._ledger.carter_equity(positions),
        )
        self._snapshots.add(snap)
        return snap

    def sync(self) -> SyncResult:
        info = self._ledger.info()
        # One second past now so a deal stamped this instant is included.
        history = self.history(info.opened_at, self._clock() + timedelta(seconds=1))
        posted = self._ledger.post_deals(history)
        balance = self._source.account_info().balance
        report = self._ledger.reconcile(history, balance)
        return SyncResult(len(history), len(posted), report)
