"""Broker-neutral trading types, mirroring the parts of MT5 that Carter uses.

Prices, volumes and money are ``Decimal``. The real MT5 gateway converts MT5's
floats to Decimal at the boundary, so everything inside Carter is exact.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import IntEnum, StrEnum


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1


class DealType(StrEnum):
    BUY = "BUY"
    SELL = "SELL"
    BALANCE = "BALANCE"  # deposits and withdrawals
    CREDIT = "CREDIT"  # broker credit: changes credit, not balance
    CHARGE = "CHARGE"
    CORRECTION = "CORRECTION"
    BONUS = "BONUS"
    COMMISSION = "COMMISSION"  # separately charged commission (daily, monthly, agent)
    INTEREST = "INTEREST"
    DIVIDEND = "DIVIDEND"
    TAX = "TAX"


class DealEntry(StrEnum):
    IN = "IN"
    OUT = "OUT"
    NONE = "NONE"  # balance operations


class DealReason(StrEnum):
    CLIENT = "CLIENT"
    EXPERT = "EXPERT"
    SL = "SL"
    TP = "TP"
    STOP_OUT = "STOP_OUT"


class AccountTradeMode(StrEnum):
    DEMO = "DEMO"
    CONTEST = "CONTEST"
    REAL = "REAL"


class Retcode(IntEnum):
    """MT5 trade server return codes used by Carter."""

    REQUOTE = 10004
    REJECT = 10006
    DONE = 10009
    DONE_PARTIAL = 10010
    INVALID = 10013
    INVALID_VOLUME = 10014
    INVALID_PRICE = 10015
    INVALID_STOPS = 10016
    TRADE_DISABLED = 10017
    MARKET_CLOSED = 10018
    NO_MONEY = 10019
    PRICE_CHANGED = 10020
    PRICE_OFF = 10021
    TOO_MANY_REQUESTS = 10024
    CONNECTION = 10031
    POSITION_CLOSED = 10036


class BrokerError(RuntimeError):
    pass


class BrokerTimeout(BrokerError):
    """No reply arrived. The order may or may not have been executed."""


class BrokerUnavailable(BrokerError):
    """The terminal or broker cannot be reached; nothing was sent."""


@dataclass(frozen=True)
class SymbolSpec:
    name: str
    base_currency: str
    profit_currency: str
    margin_currency: str
    digits: int
    tick_size: Decimal
    contract_size: Decimal
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal
    stops_level_points: int = 0
    leverage: Decimal = Decimal("500")
    trade_allowed: bool = True

    @property
    def point(self) -> Decimal:
        return Decimal(1).scaleb(-self.digits)


@dataclass(frozen=True)
class Tick:
    symbol: str
    time: datetime
    bid: Decimal
    ask: Decimal

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def mid(self) -> Decimal:
        return (self.ask + self.bid) / 2


@dataclass(frozen=True)
class AccountInfo:
    login: int
    server: str
    currency: str
    trade_mode: AccountTradeMode
    balance: Decimal
    credit: Decimal
    equity: Decimal
    margin: Decimal
    free_margin: Decimal
    margin_level: Decimal | None  # equity / margin x 100; None when no margin is used
    trade_allowed: bool = True


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: Side
    volume: Decimal
    sl: Decimal | None
    tp: Decimal | None
    magic: int
    comment: str = ""


@dataclass(frozen=True)
class OrderResult:
    retcode: Retcode
    order: int | None = None
    deal: int | None = None
    position: int | None = None
    volume: Decimal | None = None
    price: Decimal | None = None
    comment: str = ""

    @property
    def ok(self) -> bool:
        return self.retcode in (Retcode.DONE, Retcode.DONE_PARTIAL)


@dataclass(frozen=True)
class Position:
    ticket: int
    symbol: str
    side: Side
    volume: Decimal
    price_open: Decimal
    sl: Decimal | None
    tp: Decimal | None
    magic: int
    comment: str
    time: datetime
    swap: Decimal
    profit: Decimal  # floating, account currency, excludes swap and commission


@dataclass(frozen=True)
class Deal:
    ticket: int
    order: int | None
    position_id: int | None
    time: datetime
    type: DealType
    entry: DealEntry
    reason: DealReason
    symbol: str | None
    volume: Decimal
    price: Decimal
    profit: Decimal
    commission: Decimal
    swap: Decimal
    fee: Decimal
    magic: int
    comment: str
