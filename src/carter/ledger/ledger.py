"""The $100 virtual ledger: posting, balances, risk budget and reconciliation.

Two books:

- **Carter book** - the risk base. Opening capital, Carter's own realised P&L,
  commissions and swaps, and audited capital adjustments.
- **Broker book** - every MT5 deal on the account (Carter's trades, manual
  trades, deposits, withdrawals, credit, corrections). Its balance must equal the
  MT5 account balance to the cent.

Nothing is edited or deleted; corrections are reversal entries. Reconciliation
proves the books against MT5 deal history and the account balance.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal

from carter.audit.log import ActorType, AuditWriter
from carter.broker.models import Deal, Position
from carter.ledger.models import (
    AMOUNT,
    PRIMARY_TYPES,
    Book,
    DealCategory,
    EntryType,
    LedgerEntry,
    LedgerError,
    LedgerInfo,
    LedgerStore,
    UnclassifiedDeal,
    classify,
)

CENT = Decimal("0.01")


def _q(value: Decimal) -> Decimal:
    return value.quantize(AMOUNT)


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class ReconciliationReport:
    ok: bool
    issues: list[str] = field(default_factory=list)
    deals_checked: int = 0
    broker_book: Decimal = Decimal("0")
    account_balance: Decimal = Decimal("0")
    carter_book: Decimal = Decimal("0")
    carter_rebuilt: Decimal = Decimal("0")


class VirtualLedger:
    def __init__(
        self,
        store: LedgerStore,
        audit: AuditWriter,
        carter_magics: Iterable[int],
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._store = store
        self._audit = audit
        self._magics = frozenset(carter_magics)
        if not self._magics or any(m <= 0 for m in self._magics):
            raise LedgerError("Carter magic numbers must be positive")
        self._clock = clock

    # -- lifecycle ---------------------------------------------------------------------

    def open(self, *, capital: Decimal, broker_balance: Decimal, by: str,
             name: str = "Carter $100 ledger", currency: str = "USD") -> LedgerInfo:
        """Open a ledger. Only deals after this moment belong to it."""
        now = self._clock()
        info = self._store.open_ledger(name, _q(capital), currency, now)
        self._store.append([
            LedgerEntry(info.id, Book.CARTER, EntryType.OPENING_BALANCE, _q(capital), currency,
                        now, by),
            LedgerEntry(info.id, Book.BROKER, EntryType.OPENING_BALANCE, _q(broker_balance),
                        currency, now, by, reason="MT5 balance when the ledger opened"),
        ])
        self._audit.record(actor_type=ActorType.USER, actor_id=by, action="ledger.opened",
                           entity="ledger", entity_id=str(info.id),
                           details={"capital": _q(capital), "broker_balance": broker_balance})
        return info

    def info(self) -> LedgerInfo:
        info = self._store.current()
        if info is None:
            raise LedgerError("no ledger is open")
        return info

    # -- posting -------------------------------------------------------------------------

    def entries_for_deal(self, info: LedgerInfo, deal: Deal) -> list[LedgerEntry]:
        category = classify(deal, self._magics)
        cur, at, by = info.currency, deal.time, "mt5-sync"

        def entry(book: Book, kind: EntryType, amount: Decimal) -> LedgerEntry:
            return LedgerEntry(info.id, book, kind, _q(amount), cur, at, by,
                               mt5_deal_ticket=deal.ticket, position_id=deal.position_id,
                               magic=deal.magic or None)

        out: list[LedgerEntry] = []
        if category in (DealCategory.CARTER_TRADE, DealCategory.OTHER_TRADE):
            books = [Book.BROKER]
            if category is DealCategory.CARTER_TRADE:
                books.append(Book.CARTER)
            for book in books:
                pnl = EntryType.REALISED_PNL if book is Book.CARTER else EntryType.TRADE_PNL
                out.append(entry(book, pnl, deal.profit))  # always, even 0, to mark the deal
                for kind, amount in ((EntryType.COMMISSION, deal.commission),
                                     (EntryType.SWAP, deal.swap), (EntryType.FEE, deal.fee)):
                    if amount != 0:
                        out.append(entry(book, kind, amount))
        else:
            kind = {
                DealCategory.DEPOSIT: EntryType.DEPOSIT,
                DealCategory.WITHDRAWAL: EntryType.WITHDRAWAL,
                DealCategory.CREDIT: EntryType.CREDIT,
                DealCategory.OTHER_BALANCE: EntryType.OTHER_BALANCE,
            }[category]
            out.append(entry(Book.BROKER, kind, deal.profit + deal.commission + deal.fee))
        return out

    def post_deals(self, deals: Iterable[Deal]) -> list[LedgerEntry]:
        """Post deals not yet in the ledger (safe to call repeatedly with overlapping history)."""
        info = self.info()
        posted = {e.mt5_deal_ticket for e in self._store.entries(info.id)
                  if e.book is Book.BROKER and e.entry_type in PRIMARY_TYPES}
        new: list[LedgerEntry] = []
        for deal in sorted(deals, key=lambda d: d.ticket):
            if deal.time < info.opened_at or deal.ticket in posted:
                continue
            new.extend(self.entries_for_deal(info, deal))
            posted.add(deal.ticket)
        return self._store.append(new) if new else []

    def capital_adjustment(self, amount: Decimal, *, by: str, reason: str) -> LedgerEntry:
        if amount == 0:
            raise LedgerError("adjustment must not be zero")
        if len(reason.strip()) < 5:
            raise LedgerError("a reason of at least 5 characters is required")
        info = self.info()
        [stored] = self._store.append([
            LedgerEntry(info.id, Book.CARTER, EntryType.CAPITAL_ADJUSTMENT, _q(amount),
                        info.currency, self._clock(), by, reason=reason.strip()),
        ])
        self._audit.record(actor_type=ActorType.USER, actor_id=by,
                           action="ledger.capital_adjusted", entity="ledger",
                           entity_id=str(info.id),
                           details={"amount": _q(amount), "reason": reason, "alert": True})
        return stored

    def reverse(self, entry_id: int, *, by: str, reason: str) -> LedgerEntry:
        if len(reason.strip()) < 5:
            raise LedgerError("a reason of at least 5 characters is required")
        info = self.info()
        original = next((e for e in self._store.entries(info.id) if e.id == entry_id), None)
        if original is None:
            raise LedgerError(f"entry {entry_id} not found")
        [stored] = self._store.append([
            LedgerEntry(info.id, original.book, EntryType.REVERSAL, -original.amount,
                        original.currency, self._clock(), by, reason=reason.strip(),
                        mt5_deal_ticket=original.mt5_deal_ticket,
                        position_id=original.position_id, reverses_entry_id=entry_id),
        ])
        self._audit.record(actor_type=ActorType.USER, actor_id=by, action="ledger.reversed",
                           entity="ledger", entity_id=str(info.id),
                           details={"entry": entry_id, "amount": -original.amount,
                                    "reason": reason, "alert": True})
        return stored

    # -- balances and risk ------------------------------------------------------------------

    def balance(self, book: Book) -> Decimal:
        info = self.info()
        return sum(
            (e.amount for e in self._store.entries(info.id)
             if e.book is book and e.entry_type is not EntryType.CREDIT),
            Decimal("0"),
        )

    def carter_equity(self, positions: Iterable[Position]) -> Decimal:
        floating = sum((p.profit + p.swap for p in positions if p.magic in self._magics),
                       Decimal("0"))
        return self.balance(Book.CARTER) + floating

    def risk_base(self, positions: Sequence[Position], broker_equity: Decimal) -> Decimal:
        """The smallest of ledger balance, ledger equity and broker equity."""
        return min(self.balance(Book.CARTER), self.carter_equity(positions), broker_equity)

    def risk_budget(self, positions: Sequence[Position], broker_equity: Decimal,
                    fraction: Decimal) -> Decimal:
        base = self.risk_base(positions, broker_equity)
        if base <= 0:
            return Decimal("0.0000")
        return (base * fraction).quantize(AMOUNT, rounding=ROUND_DOWN)

    # -- reconciliation ------------------------------------------------------------------

    def reconcile(self, history: Sequence[Deal], account_balance: Decimal) -> ReconciliationReport:
        """Prove the books against MT5. Any issue means trading must stay halted."""
        info = self.info()
        entries = self._store.entries(info.id)
        in_scope = [d for d in history if d.time >= info.opened_at]
        issues: list[str] = []

        # 1. Every MT5 deal is in the broker book exactly once, and nothing else is.
        primary: Counter[int] = Counter(
            e.mt5_deal_ticket for e in entries
            if e.book is Book.BROKER and e.entry_type in PRIMARY_TYPES
            and e.mt5_deal_ticket is not None
        )
        history_tickets = {d.ticket for d in in_scope}
        missing = sorted(history_tickets - set(primary))
        unknown = sorted(t for t in primary if t not in history_tickets)
        doubled = sorted(t for t, n in primary.items() if n > 1)
        if missing:
            issues.append(f"MT5 deals not in the ledger: {missing}")
        if unknown:
            issues.append(f"ledger deals not in MT5 history: {unknown}")
        if doubled:
            issues.append(f"deals posted more than once: {doubled}")

        # 2. The broker book equals the account balance to the cent.
        broker_book = self.balance(Book.BROKER)
        if broker_book.quantize(CENT) != account_balance.quantize(CENT):
            issues.append(f"broker book {broker_book} does not match MT5 balance "
                          f"{account_balance}")

        # 3. The Carter book rebuilt from MT5 history equals the stored Carter book.
        rebuilt = Decimal("0")
        for e in entries:
            if e.book is Book.CARTER and e.entry_type in (EntryType.OPENING_BALANCE,
                                                          EntryType.CAPITAL_ADJUSTMENT):
                rebuilt += e.amount
        try:
            for deal in in_scope:
                for e in self.entries_for_deal(info, deal):
                    if e.book is Book.CARTER:
                        rebuilt += e.amount
        except UnclassifiedDeal as exc:
            issues.append(str(exc))
        carter_book = self.balance(Book.CARTER)
        if rebuilt.quantize(CENT) != carter_book.quantize(CENT):
            issues.append(f"Carter book {carter_book} does not match the rebuild {rebuilt}")

        report = ReconciliationReport(not issues, issues, len(in_scope), broker_book,
                                      account_balance, carter_book, rebuilt)
        self._audit.record(actor_type=ActorType.ENGINE, actor_id="ledger",
                           action="ledger.reconciled", entity="ledger", entity_id=str(info.id),
                           details={"ok": report.ok, "issues": issues,
                                    "deals": report.deals_checked,
                                    "broker_book": broker_book, "carter_book": carter_book,
                                    "alert": not report.ok})
        return report
