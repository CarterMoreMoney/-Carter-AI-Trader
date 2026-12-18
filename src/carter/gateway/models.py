"""Records the gateway reports in addition to the broker-neutral models."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class SymbolTradeMode(StrEnum):
    DISABLED = "DISABLED"
    LONG_ONLY = "LONG_ONLY"
    SHORT_ONLY = "SHORT_ONLY"
    CLOSE_ONLY = "CLOSE_ONLY"
    FULL = "FULL"


@dataclass(frozen=True)
class SymbolInfo:
    """Everything MT5 reports about a symbol that Carter's checks and sizing use."""

    name: str
    path: str
    description: str
    digits: int
    point: Decimal
    tick_size: Decimal
    tick_value: Decimal
    tick_value_profit: Decimal
    tick_value_loss: Decimal
    contract_size: Decimal
    volume_min: Decimal
    volume_step: Decimal
    volume_max: Decimal
    stops_level_points: int
    freeze_level_points: int
    currency_base: str
    currency_profit: str
    currency_margin: str
    trade_mode: SymbolTradeMode
    filling_mode: int
    swap_mode: int
    swap_long: Decimal
    swap_short: Decimal
    visible: bool


@dataclass(frozen=True)
class TerminalStatus:
    connected: bool
    trade_allowed: bool  # "Allow algorithmic trading" in the terminal
    build: int
    company: str
    name: str


@dataclass(frozen=True)
class Candle:
    time: datetime  # UTC open time
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    tick_volume: int
    spread_points: int
