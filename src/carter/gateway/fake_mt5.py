"""A stand-in for the MetaTrader5 Python package, for tests on any OS.

It reproduces the call shapes and return types Carter's adapter relies on:
named-tuple-like records, ``None`` plus ``last_error()`` on failure, floats for
prices and money, integer codes, and server-time epoch seconds. Values are
illustrative assumptions, not Deriv data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any

TIMEFRAME_M1, TIMEFRAME_M5, TIMEFRAME_M15, TIMEFRAME_H1, TIMEFRAME_H4, TIMEFRAME_D1 = (
    1, 5, 15, 16385, 16388, 16408)


def _symbol(name: str, base: str, profit: str, digits: int, contract: float,
            tick_value: float, path: str) -> SimpleNamespace:
    point = 10 ** -digits
    return SimpleNamespace(
        name=name, path=path, description=f"{base} vs {profit}", digits=digits, point=point,
        trade_tick_size=point, trade_tick_value=tick_value, trade_tick_value_profit=tick_value,
        trade_tick_value_loss=tick_value, trade_contract_size=contract, volume_min=0.01,
        volume_step=0.01, volume_max=50.0, trade_stops_level=0, trade_freeze_level=0,
        currency_base=base, currency_profit=profit, currency_margin=base, trade_mode=4,
        filling_mode=1, swap_mode=1, swap_long=-7.5, swap_short=2.1, visible=True,
    )


@dataclass
class FakeMt5:
    trade_mode: int = 0  # 0 demo, 1 contest, 2 real
    initialize_ok: bool = True
    connected: bool = True
    algo_trading: bool = True
    server_offset_seconds: int = 0  # what MT5's clock adds to UTC
    balance: float = 10000.0
    equity: float = 9999.7
    symbols: dict[str, SimpleNamespace] = field(default_factory=lambda: {
        "EURUSD": _symbol("EURUSD", "EUR", "USD", 5, 100000, 1.0, "Forex\\Major\\EURUSD"),
        "USDJPY": _symbol("USDJPY", "USD", "JPY", 3, 100000, 0.6667, "Forex\\Major\\USDJPY"),
        "XAUUSD": _symbol("XAUUSD", "XAU", "USD", 2, 100, 1.0, "Metals\\XAUUSD"),
    })
    ticks: dict[str, tuple[float, float, float]] = field(default_factory=dict)
    positions: list[SimpleNamespace] = field(default_factory=list)
    deals: list[SimpleNamespace] = field(default_factory=list)
    rates: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = field(default_factory=list)
    _error: tuple[int, str] = (1, "Success")
    _initialised: bool = False

    TIMEFRAME_M1 = TIMEFRAME_M1
    TIMEFRAME_M5 = TIMEFRAME_M5
    TIMEFRAME_M15 = TIMEFRAME_M15
    TIMEFRAME_H1 = TIMEFRAME_H1
    TIMEFRAME_H4 = TIMEFRAME_H4
    TIMEFRAME_D1 = TIMEFRAME_D1

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def _fail(self, code: int, message: str) -> None:
        self._error = (code, message)

    def _need_init(self) -> bool:
        if not self._initialised:
            self._fail(-10004, "No IPC connection")
            return False
        return True

    # -- module functions --------------------------------------------------------

    def initialize(self, **kwargs: Any) -> bool:
        self._record("initialize", **{k: v for k, v in kwargs.items() if k != "password"})
        if not self.initialize_ok:
            self._fail(-6, "Terminal: Authorization failed")
            return False
        self._initialised = True
        return True

    def shutdown(self) -> None:
        self._record("shutdown")
        self._initialised = False

    def last_error(self) -> tuple[int, str]:
        return self._error

    def terminal_info(self) -> SimpleNamespace | None:
        if not self._need_init():
            return None
        return SimpleNamespace(connected=self.connected, trade_allowed=self.algo_trading,
                               build=4755, company="Deriv.com Limited (fake)",
                               name="MetaTrader 5 (fake)")

    def account_info(self) -> SimpleNamespace | None:
        if not self._need_init():
            return None
        return SimpleNamespace(
            login=12345678, server="Deriv-Demo (fake)", currency="USD", trade_mode=self.trade_mode,
            leverage=1000, balance=self.balance, credit=0.0, equity=self.equity, margin=2.2,
            margin_free=9997.5, margin_level=454531.82, trade_allowed=True,
            trade_expert=self.algo_trading,
        )

    def symbols_get(self, group: str | None = None) -> tuple[SimpleNamespace, ...] | None:
        if not self._need_init():
            return None
        return tuple(self.symbols.values())

    def symbol_info(self, name: str) -> SimpleNamespace | None:
        if not self._need_init():
            return None
        if name not in self.symbols:
            self._fail(-1, f"symbol {name} not found")
            return None
        return self.symbols[name]

    def symbol_select(self, name: str, enable: bool = True) -> bool:
        return self._need_init() and name in self.symbols

    def symbol_info_tick(self, name: str) -> SimpleNamespace | None:
        if not self._need_init():
            return None
        if name not in self.ticks:
            self._fail(-1, f"no tick for {name}")
            return None
        bid, ask, utc_seconds = self.ticks[name]
        server = utc_seconds + self.server_offset_seconds
        return SimpleNamespace(time=int(server), time_msc=int(server * 1000), bid=bid, ask=ask)

    def positions_get(self, symbol: str | None = None) -> tuple[SimpleNamespace, ...] | None:
        if not self._need_init():
            return None
        return tuple(p for p in self.positions if symbol is None or p.symbol == symbol)

    def history_deals_get(self, date_from: datetime, date_to: datetime
                          ) -> tuple[SimpleNamespace, ...] | None:
        self._record("history_deals_get", date_from, date_to)
        if not self._need_init():
            return None
        lo, hi = date_from.timestamp(), date_to.timestamp()
        return tuple(d for d in self.deals if lo <= d.time_msc / 1000 < hi)

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start: int,
                            count: int) -> list[dict[str, Any]] | None:
        if not self._need_init():
            return None
        data = self.rates.get(symbol, [])
        end = len(data) - start
        return data[max(0, end - count):max(0, end)]

    def order_calc_profit(self, action: int, symbol: str, volume: float, price_open: float,
                          price_close: float) -> float | None:
        if not self._need_init():
            return None
        s = self.symbols[symbol]
        sign = 1 if action == 0 else -1
        raw = float((price_close - price_open) * s.trade_contract_size * volume * sign)
        return raw / price_close if s.currency_profit == "JPY" else raw

    def order_calc_margin(self, action: int, symbol: str, volume: float,
                          price: float) -> float | None:
        if not self._need_init():
            return None
        s = self.symbols[symbol]
        units = float(s.trade_contract_size * volume)
        return (units if s.currency_base == "USD" else units * price) / 1000


def deal(ticket: int, server_seconds: float, *, type: int = 0, entry: int = 0, magic: int = 7001,
         profit: float = 0.0, commission: float = 0.0, swap: float = 0.0, fee: float = 0.0,
         symbol: str = "EURUSD", volume: float = 0.01, price: float = 1.1001,
         position_id: int = 0, reason: int = 3, comment: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        ticket=ticket, order=ticket, time=int(server_seconds), time_msc=int(server_seconds * 1000),
        type=type, entry=entry, magic=magic, position_id=position_id, reason=reason,
        volume=volume, price=price, commission=commission, swap=swap, profit=profit, fee=fee,
        symbol=symbol, comment=comment,
    )
