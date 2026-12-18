"""Ledger records, deal classification, and the storage interface."""

from __future__ import annotations

import itertools
import threading
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from carter.broker.models import Deal, DealType

AMOUNT = Decimal("0.0001")


class Book(StrEnum):
    CARTER = "CARTER"  # the virtual risk base: Carter's trades only
    BROKER = "BROKER"  # every deal on the MT5 account


class EntryType(StrEnum):
    OPENING_BALANCE = "OPENING_BALANCE"
    REALISED_PNL = "REALISED_PNL"  # Carter book: profit or loss of Carter's deals
    TRADE_PNL = "TRADE_PNL"  # broker book: profit or loss of any trade deal
    COMMISSION = "COMMISSION"
    SWAP = "SWAP"
    FEE = "FEE"
    CAPITAL_ADJUSTMENT = "CAPITAL_ADJUSTMENT"
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"
    CREDIT = "CREDIT"  # changes MT5 credit, not balance
    OTHER_BALANCE = "OTHER_BALANCE"  # charges, corrections, bonuses, separate commissions
    REVERSAL = "REVERSAL"


# The entry that represents "this deal was posted" in each book.
PRIMARY_TYPES = frozenset({EntryType.REALISED_PNL, EntryType.TRADE_PNL, EntryType.DEPOSIT,
                           EntryType.WITHDRAWAL, EntryType.CREDIT, EntryType.OTHER_BALANCE})


class DealCategory(StrEnum):
    CARTER_TRADE = "CARTER_TRADE"
    OTHER_TRADE = "OTHER_TRADE"  # manual trades or other programs
    DEPOSIT = "DEPOSIT"
    WITHDRAWAL = "WITHDRAWAL"
    CREDIT = "CREDIT"
    OTHER_BALANCE = "OTHER_BALANCE"


class LedgerError(RuntimeError):
    pass


class UnclassifiedDeal(LedgerError):
    pass


class DuplicatePosting(LedgerError):
    pass


def classify(deal: Deal, carter_magics: frozenset[int]) -> DealCategory:
    if deal.type in (DealType.BUY, DealType.SELL):
        return DealCategory.CARTER_TRADE if deal.magic in carter_magics else DealCategory.OTHER_TRADE
    if deal.type is DealType.BALANCE:
        if deal.profit > 0:
            return DealCategory.DEPOSIT
        if deal.profit < 0:
            return DealCategory.WITHDRAWAL
        return DealCategory.OTHER_BALANCE
    if deal.type is DealType.CREDIT:
        return DealCategory.CREDIT
    if deal.type in (DealType.CHARGE, DealType.CORRECTION, DealType.BONUS, DealType.COMMISSION,
                     DealType.INTEREST, DealType.DIVIDEND, DealType.TAX):
        return DealCategory.OTHER_BALANCE
    raise UnclassifiedDeal(f"deal {deal.ticket} of type {deal.type} has no category")


@dataclass(frozen=True)
class LedgerInfo:
    id: uuid.UUID
    name: str
    opening_capital: Decimal
    currency: str
    opened_at: datetime
    status: str = "OPEN"


@dataclass(frozen=True)
class LedgerEntry:
    ledger_id: uuid.UUID
    book: Book
    entry_type: EntryType
    amount: Decimal
    currency: str
    occurred_at: datetime
    created_by: str
    mt5_deal_ticket: int | None = None
    position_id: int | None = None
    magic: int | None = None
    reason: str | None = None
    reverses_entry_id: int | None = None
    id: int | None = None  # assigned by the store


class LedgerStore(Protocol):
    def open_ledger(self, name: str, capital: Decimal, currency: str,
                    at: datetime) -> LedgerInfo: ...
    def current(self) -> LedgerInfo | None: ...
    def append(self, entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
        """Store all entries or none; raise DuplicatePosting if a deal part is already posted."""
        ...
    def entries(self, ledger_id: uuid.UUID) -> list[LedgerEntry]: ...


class InMemoryLedgerStore:
    """Reference store applying the same rules as the database schema."""

    def __init__(self) -> None:
        self._ledgers: list[LedgerInfo] = []
        self._entries: list[LedgerEntry] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def open_ledger(self, name: str, capital: Decimal, currency: str,
                    at: datetime) -> LedgerInfo:
        with self._lock:
            if any(ledger.status == "OPEN" for ledger in self._ledgers):
                raise LedgerError("a ledger is already open")
            info = LedgerInfo(uuid.uuid4(), name, capital, currency, at)
            self._ledgers.append(info)
            return info

    def current(self) -> LedgerInfo | None:
        with self._lock:
            return next((x for x in self._ledgers if x.status == "OPEN"), None)

    def append(self, entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
        with self._lock:
            keys = {self._key(e) for e in self._entries if self._key(e)}
            stored: list[LedgerEntry] = []
            for e in entries:
                k = self._key(e)
                if k is not None and k in keys:
                    raise DuplicatePosting(f"deal {e.mt5_deal_ticket} {e.entry_type} already posted")
                if k is not None:
                    keys.add(k)
                if e.entry_type is EntryType.REVERSAL:
                    self._check_reversal(e, stored)
                stored.append(replace(e, id=next(self._ids)))
            self._entries.extend(stored)
            return stored

    def entries(self, ledger_id: uuid.UUID) -> list[LedgerEntry]:
        with self._lock:
            return [e for e in self._entries if e.ledger_id == ledger_id]

    @staticmethod
    def _key(e: LedgerEntry) -> tuple[uuid.UUID, Book, int, EntryType] | None:
        if e.mt5_deal_ticket is None or e.entry_type is EntryType.REVERSAL:
            return None
        return (e.ledger_id, e.book, e.mt5_deal_ticket, e.entry_type)

    def _check_reversal(self, e: LedgerEntry, pending: Iterable[LedgerEntry]) -> None:
        everything = [*self._entries, *pending]
        original = next((x for x in everything if x.id == e.reverses_entry_id), None)
        if original is None or original.entry_type is EntryType.REVERSAL \
                or original.book is not e.book or original.amount != -e.amount:
            raise LedgerError("a reversal must exactly negate one non-reversal entry")
        if any(x.reverses_entry_id == e.reverses_entry_id for x in everything):
            raise LedgerError("entry already reversed")
