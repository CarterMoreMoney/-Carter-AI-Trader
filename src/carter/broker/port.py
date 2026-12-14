"""The one interface every broker implementation provides.

``SimulatedBroker`` implements it now; the Windows MT5 gateway client will
implement it in Phase 2. Strategy, risk and ledger code depend only on this.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Protocol

from carter.broker.models import (
    AccountInfo,
    Deal,
    OrderRequest,
    OrderResult,
    Position,
    Side,
    SymbolSpec,
    Tick,
)


class BrokerPort(Protocol):
    def account_info(self) -> AccountInfo: ...
    def symbol_spec(self, symbol: str) -> SymbolSpec: ...
    def tick(self, symbol: str) -> Tick: ...
    def positions(self, symbol: str | None = None) -> list[Position]: ...
    def history_deals(self, start: datetime, end: datetime) -> list[Deal]: ...
    def calc_profit(self, side: Side, symbol: str, volume: Decimal, price_open: Decimal,
                    price_close: Decimal) -> Decimal: ...
    def calc_margin(self, side: Side, symbol: str, volume: Decimal, price: Decimal) -> Decimal: ...
    def order_send(self, request: OrderRequest) -> OrderResult: ...
    def modify_position(self, ticket: int, sl: Decimal | None, tp: Decimal | None) -> OrderResult: ...
    def close_position(self, ticket: int, comment: str = "") -> OrderResult: ...
