"""Read-only adapter over the MetaTrader5 Python package.

This is the only code in Carter that talks to MT5. It converts MT5's floats to
exact Decimals, its integer codes to Carter's enums, and its server-time
timestamps to UTC. In Phase 2 it can only read: there is no order method.

It refuses any account that is not a demo: ``connect`` and every later call
check the account type and raise ``RealAccountRefused`` otherwise.

The ``mt5`` argument is the MetaTrader5 module on Windows, or
``carter.gateway.fake_mt5`` in tests.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from carter.broker.models import (
    AccountInfo,
    AccountTradeMode,
    BrokerUnavailable,
    Deal,
    DealEntry,
    DealReason,
    DealType,
    Position,
    Side,
    Tick,
)
from carter.gateway.models import Candle, SymbolInfo, SymbolTradeMode, TerminalStatus

# MT5 integer codes (MetaTrader5 module constants).
_ACCOUNT_MODES = {0: AccountTradeMode.DEMO, 1: AccountTradeMode.CONTEST, 2: AccountTradeMode.REAL}
_DEAL_TYPES = {
    0: DealType.BUY, 1: DealType.SELL, 2: DealType.BALANCE, 3: DealType.CREDIT,
    4: DealType.CHARGE, 5: DealType.CORRECTION, 6: DealType.BONUS, 7: DealType.COMMISSION,
    8: DealType.COMMISSION, 9: DealType.COMMISSION, 10: DealType.COMMISSION,
    11: DealType.COMMISSION, 12: DealType.INTEREST, 15: DealType.DIVIDEND,
    16: DealType.DIVIDEND, 17: DealType.TAX,
}
_DEAL_ENTRIES = {0: DealEntry.IN, 1: DealEntry.OUT, 2: DealEntry.OUT, 3: DealEntry.OUT}
_DEAL_REASONS = {0: DealReason.CLIENT, 1: DealReason.CLIENT, 2: DealReason.CLIENT,
                 3: DealReason.EXPERT, 4: DealReason.SL, 5: DealReason.TP, 6: DealReason.STOP_OUT}
_SYMBOL_TRADE_MODES = {0: SymbolTradeMode.DISABLED, 1: SymbolTradeMode.LONG_ONLY,
                       2: SymbolTradeMode.SHORT_ONLY, 3: SymbolTradeMode.CLOSE_ONLY,
                       4: SymbolTradeMode.FULL}
_TIMEFRAMES = {"M1": "TIMEFRAME_M1", "M5": "TIMEFRAME_M5", "M15": "TIMEFRAME_M15",
               "H1": "TIMEFRAME_H1", "H4": "TIMEFRAME_H4", "D1": "TIMEFRAME_D1"}
ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1


class RealAccountRefused(RuntimeError):
    """The terminal is not logged in to a demo account. Carter will not use it."""


class UnknownMt5Code(RuntimeError):
    """MT5 returned a code Carter does not know; nothing is guessed."""


@dataclass(frozen=True)
class Credentials:
    login: int
    password: str
    server: str

    def __repr__(self) -> str:  # never print the password
        return f"Credentials(login={self.login}, server={self.server!r}, password=***)"


def dec(value: float | int, places: int) -> Decimal:
    """Exact decimal from an MT5 float, rounded to the stated places."""
    return Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-places))


def _places(step: float) -> int:
    exponent = Decimal(repr(float(step))).normalize().as_tuple().exponent
    return max(0, -int(exponent))


def _lookup(table: dict[int, Any], code: int, what: str) -> Any:
    try:
        return table[int(code)]
    except KeyError:
        raise UnknownMt5Code(f"unknown MT5 {what} code {code}") from None


class Mt5Adapter:
    def __init__(self, mt5: Any, server_offset: timedelta = timedelta(0)) -> None:
        """``server_offset`` = broker server time minus UTC (measured in Phase 2)."""
        self._mt5 = mt5
        self._offset = server_offset
        self._money_places = 2

    # -- connection ---------------------------------------------------------------

    def connect(self, credentials: Credentials, terminal_path: str | None = None,
                timeout_ms: int = 60_000) -> AccountInfo:
        kwargs: dict[str, Any] = {"login": credentials.login, "password": credentials.password,
                                  "server": credentials.server, "timeout": timeout_ms,
                                  "portable": True}
        if terminal_path:
            kwargs["path"] = terminal_path
        if not self._mt5.initialize(**kwargs):
            code, message = self._mt5.last_error()
            raise BrokerUnavailable(f"MT5 initialize failed: {code} {message}")
        try:
            return self.account_info()
        except RealAccountRefused:
            self._mt5.shutdown()
            raise

    def shutdown(self) -> None:
        self._mt5.shutdown()

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        result = getattr(self._mt5, name)(*args, **kwargs)
        if result is None:
            code, message = self._mt5.last_error()
            raise BrokerUnavailable(f"MT5 {name} failed: {code} {message}")
        return result

    # -- time ------------------------------------------------------------------------

    def _utc(self, server_seconds: float) -> datetime:
        return datetime.fromtimestamp(server_seconds, UTC) - self._offset

    def _server(self, utc: datetime) -> datetime:
        return (utc.astimezone(UTC) + self._offset).replace(tzinfo=UTC)

    # -- reads -------------------------------------------------------------------------

    def terminal_status(self) -> TerminalStatus:
        t = self._call("terminal_info")
        return TerminalStatus(connected=bool(t.connected), trade_allowed=bool(t.trade_allowed),
                              build=int(t.build), company=str(t.company), name=str(t.name))

    def account_info(self) -> AccountInfo:
        a = self._call("account_info")
        mode = _lookup(_ACCOUNT_MODES, a.trade_mode, "account trade mode")
        if mode is not AccountTradeMode.DEMO:
            raise RealAccountRefused(
                f"account {a.login} on {a.server} is a {mode.value} account; "
                "Carter uses demo accounts only"
            )
        level = None if not a.margin else dec(a.margin_level, 2)
        return AccountInfo(
            login=int(a.login), server=str(a.server), currency=str(a.currency), trade_mode=mode,
            balance=dec(a.balance, 2), credit=dec(a.credit, 2), equity=dec(a.equity, 2),
            margin=dec(a.margin, 2), free_margin=dec(a.margin_free, 2), margin_level=level,
            trade_allowed=bool(a.trade_allowed) and bool(a.trade_expert),
        )

    def _require_demo(self) -> None:
        self.account_info()

    def symbols(self, group: str | None = None) -> list[SymbolInfo]:
        self._require_demo()
        raw = self._call("symbols_get", group=group) if group else self._call("symbols_get")
        return [self._symbol(s) for s in raw]

    def symbol_info(self, name: str) -> SymbolInfo:
        self._require_demo()
        return self._symbol(self._call("symbol_info", name))

    def select(self, name: str) -> None:
        if not self._mt5.symbol_select(name, True):
            code, message = self._mt5.last_error()
            raise BrokerUnavailable(f"cannot select {name}: {code} {message}")

    def _symbol(self, s: Any) -> SymbolInfo:
        digits = int(s.digits)
        vplaces = _places(s.volume_step)
        return SymbolInfo(
            name=str(s.name), path=str(s.path), description=str(s.description), digits=digits,
            point=dec(s.point, digits), tick_size=dec(s.trade_tick_size, digits),
            tick_value=dec(s.trade_tick_value, 10),
            tick_value_profit=dec(s.trade_tick_value_profit, 10),
            tick_value_loss=dec(s.trade_tick_value_loss, 10),
            contract_size=dec(s.trade_contract_size, 4),
            volume_min=dec(s.volume_min, vplaces), volume_step=dec(s.volume_step, vplaces),
            volume_max=dec(s.volume_max, vplaces),
            stops_level_points=int(s.trade_stops_level),
            freeze_level_points=int(s.trade_freeze_level),
            currency_base=str(s.currency_base), currency_profit=str(s.currency_profit),
            currency_margin=str(s.currency_margin),
            trade_mode=_lookup(_SYMBOL_TRADE_MODES, s.trade_mode, "symbol trade mode"),
            filling_mode=int(s.filling_mode), swap_mode=int(s.swap_mode),
            swap_long=dec(s.swap_long, 6), swap_short=dec(s.swap_short, 6),
            visible=bool(s.visible),
        )

    def tick(self, name: str) -> Tick:
        self._require_demo()
        info = self._call("symbol_info", name)
        t = self._call("symbol_info_tick", name)
        digits = int(info.digits)
        return Tick(symbol=name, time=self._utc(t.time_msc / 1000),
                    bid=dec(t.bid, digits), ask=dec(t.ask, digits))

    def positions(self, symbol: str | None = None) -> list[Position]:
        self._require_demo()
        raw = (self._call("positions_get", symbol=symbol) if symbol
               else self._call("positions_get"))
        out: list[Position] = []
        for p in raw:
            digits = int(self._call("symbol_info", p.symbol).digits)
            out.append(Position(
                ticket=int(p.ticket), symbol=str(p.symbol),
                side=Side.BUY if p.type == ORDER_TYPE_BUY else Side.SELL,
                volume=dec(p.volume, 2), price_open=dec(p.price_open, digits),
                sl=dec(p.sl, digits) if p.sl else None, tp=dec(p.tp, digits) if p.tp else None,
                magic=int(p.magic), comment=str(p.comment), time=self._utc(p.time),
                swap=dec(p.swap, 2), profit=dec(p.profit, 2),
            ))
        return out

    def history_deals(self, start: datetime, end: datetime) -> list[Deal]:
        """Deals whose UTC time is in [start, end)."""
        self._require_demo()
        raw = self._call("history_deals_get", self._server(start), self._server(end))
        deals: list[Deal] = []
        for d in raw:
            when = self._utc(d.time_msc / 1000)
            if not (start <= when < end):
                continue
            deals.append(Deal(
                ticket=int(d.ticket), order=int(d.order) or None,
                position_id=int(d.position_id) or None, time=when,
                type=_lookup(_DEAL_TYPES, d.type, "deal type"),
                entry=_lookup(_DEAL_ENTRIES, d.entry, "deal entry")
                if d.type in (0, 1) else DealEntry.NONE,
                reason=_DEAL_REASONS.get(int(d.reason), DealReason.CLIENT),
                symbol=str(d.symbol) or None, volume=dec(d.volume, 2),
                price=Decimal(repr(float(d.price))), profit=dec(d.profit, 2),
                commission=dec(d.commission, 2), swap=dec(d.swap, 2), fee=dec(d.fee, 2),
                magic=int(d.magic), comment=str(d.comment),
            ))
        return sorted(deals, key=lambda x: x.ticket)

    def rates(self, symbol: str, timeframe: str, count: int, start: int = 0) -> list[Candle]:
        """Closed-or-forming candles, oldest first. ``start`` counts back from the newest (0)."""
        self._require_demo()
        if timeframe not in _TIMEFRAMES:
            raise ValueError(f"unsupported timeframe {timeframe}")
        if not 1 <= count <= 100_000:
            raise ValueError("count must be between 1 and 100000")
        if start < 0:
            raise ValueError("start must not be negative")
        tf = getattr(self._mt5, _TIMEFRAMES[timeframe])
        digits = int(self._call("symbol_info", symbol).digits)
        rows: Sequence[Any] = self._call("copy_rates_from_pos", symbol, tf, start, count)
        return [
            Candle(time=self._utc(r["time"]), open=dec(r["open"], digits),
                   high=dec(r["high"], digits), low=dec(r["low"], digits),
                   close=dec(r["close"], digits), tick_volume=int(r["tick_volume"]),
                   spread_points=int(r["spread"]))
            for r in rows
        ]

    def calc_profit(self, side: Side, symbol: str, volume: Decimal, price_open: Decimal,
                    price_close: Decimal) -> Decimal:
        self._require_demo()
        action = ORDER_TYPE_BUY if side is Side.BUY else ORDER_TYPE_SELL
        value = self._call("order_calc_profit", action, symbol, float(volume),
                           float(price_open), float(price_close))
        return dec(value, self._money_places)

    def calc_margin(self, side: Side, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        self._require_demo()
        action = ORDER_TYPE_BUY if side is Side.BUY else ORDER_TYPE_SELL
        value = self._call("order_calc_margin", action, symbol, float(volume), float(price))
        return dec(value, self._money_places)
