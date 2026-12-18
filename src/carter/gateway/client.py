"""The engine's side of the gateway: signed HTTP calls returning Carter records.

In Phase 2 the client is read-only: ``order_send``, ``modify_position`` and
``close_position`` raise ``GatewayReadOnly`` without contacting the gateway.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import httpx

from carter.broker.models import (
    AccountInfo,
    BrokerError,
    BrokerTimeout,
    BrokerUnavailable,
    Deal,
    OrderRequest,
    OrderResult,
    Position,
    Side,
    Tick,
)
from carter.gateway.models import Candle, SymbolInfo, TerminalStatus
from carter.gateway.signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, sign
from carter.gateway.wire import from_json


class GatewayReadOnly(BrokerError):
    """Trading through the gateway is not available in this phase."""


class GatewayRefused(BrokerError):
    pass


class GatewayClient:
    def __init__(self, base_url: str, key: str, *, timeout_s: float = 10.0,
                 http: httpx.Client | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._http = http or httpx.Client(base_url=base_url, timeout=timeout_s)
        self._key = key
        self._clock = clock

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, **params: Any) -> Any:
        query = urlencode({k: v for k, v in params.items() if v is not None})
        target = f"{path}?{query}" if query else path
        ts = int(self._clock())
        headers = {TIMESTAMP_HEADER: str(ts), SIGNATURE_HEADER: sign(self._key, "GET", target, ts)}
        try:
            response = self._http.get(target, headers=headers)
        except httpx.TimeoutException as exc:
            raise BrokerTimeout(f"gateway did not answer: {exc}") from exc
        except httpx.TransportError as exc:
            raise BrokerUnavailable(f"gateway unreachable: {exc}") from exc
        if response.status_code == 503:
            raise BrokerUnavailable(response.json().get("detail", "MT5 unavailable"))
        if response.status_code != 200:
            raise GatewayRefused(f"gateway answered {response.status_code}: {response.text}")
        return response.json()

    # -- reads ------------------------------------------------------------------------

    def health(self) -> bool:
        try:
            return bool(self._http.get("/health").json().get("status") == "ok")
        except httpx.HTTPError:
            return False

    def terminal_status(self) -> TerminalStatus:
        return from_json(TerminalStatus, self._get("/terminal"))

    def account_info(self) -> AccountInfo:
        return from_json(AccountInfo, self._get("/account"))

    def symbols(self, group: str | None = None) -> list[SymbolInfo]:
        return [from_json(SymbolInfo, s) for s in self._get("/symbols", group=group)]

    def symbol_info(self, name: str) -> SymbolInfo:
        return from_json(SymbolInfo, self._get(f"/symbols/{name}"))

    def tick(self, symbol: str) -> Tick:
        return from_json(Tick, self._get(f"/ticks/{symbol}"))

    def positions(self, symbol: str | None = None) -> list[Position]:
        return [from_json(Position, p) for p in self._get("/positions", symbol=symbol)]

    def history_deals(self, start: datetime, end: datetime) -> list[Deal]:
        rows = self._get("/deals", start=start.isoformat(), end=end.isoformat())
        return [from_json(Deal, d) for d in rows]

    def rates(self, symbol: str, timeframe: str, count: int, start: int = 0) -> list[Candle]:
        rows = self._get(f"/rates/{symbol}", timeframe=timeframe, count=count, start=start)
        return [from_json(Candle, r) for r in rows]

    def calc_profit(self, side: Side, symbol: str, volume: Decimal, price_open: Decimal,
                    price_close: Decimal) -> Decimal:
        data = self._get("/calc/profit", symbol=symbol, side=side.value, volume=str(volume),
                         price_open=str(price_open), price_close=str(price_close))
        return Decimal(data["profit"])

    def calc_margin(self, side: Side, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        data = self._get("/calc/margin", symbol=symbol, side=side.value, volume=str(volume),
                         price=str(price))
        return Decimal(data["margin"])

    # -- trading: not in Phase 2 -----------------------------------------------------------

    def order_send(self, request: OrderRequest) -> OrderResult:
        raise GatewayReadOnly("the gateway is read-only in Phase 2; no orders can be sent")

    def modify_position(self, ticket: int, sl: Decimal | None, tp: Decimal | None) -> OrderResult:
        raise GatewayReadOnly("the gateway is read-only in Phase 2")

    def close_position(self, ticket: int, comment: str = "") -> OrderResult:
        raise GatewayReadOnly("the gateway is read-only in Phase 2")
