"""In-memory broker that behaves like MT5 where it matters to Carter.

- BUY fills at the ask; SELL fills at the bid.
- A BUY's stop and target trigger on the bid; a SELL's on the ask.
- A price that jumps through a stop fills at the jumped-to price (gaps are real).
- Commission is charged on each deal; swap accrues on the position and is
  settled in the closing deal, as MT5 reports it.
- Deposits, withdrawals and credit appear as balance/credit deals.
- Faults can be injected to rehearse timeouts and rejections.

It never connects to anything and always reports a DEMO account.
"""

from __future__ import annotations

import itertools
import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum

from carter.broker.guards import GuardRefusal, check_request, check_stops, check_volume
from carter.broker.models import (
    AccountInfo,
    AccountTradeMode,
    BrokerError,
    BrokerTimeout,
    Deal,
    DealEntry,
    DealReason,
    DealType,
    OrderRequest,
    OrderResult,
    Position,
    Retcode,
    Side,
    SymbolSpec,
    Tick,
)

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


class FaultKind(Enum):
    TIMEOUT_BEFORE_SEND = "timeout_before_send"  # nothing executed, caller gets a timeout
    TIMEOUT_AFTER_FILL = "timeout_after_fill"  # executed, but the reply is lost
    REJECT = "reject"  # broker answers with a retcode


@dataclass(frozen=True)
class Fault:
    kind: FaultKind
    retcode: Retcode = Retcode.REJECT


def _utcnow() -> datetime:
    return datetime.now(UTC)


class SimulatedBroker:
    def __init__(
        self,
        specs: Mapping[str, SymbolSpec],
        *,
        balance: Decimal = Decimal("10000.00"),
        currency: str = "USD",
        commission_per_lot_per_side: Decimal = Decimal("0"),
        slippage_points: int = 0,
        clock: Callable[[], datetime] = _utcnow,
        login: int = 1,
        server: str = "Carter-Simulated",
    ) -> None:
        self._specs = dict(specs)
        self._currency = currency
        self._commission = commission_per_lot_per_side
        self._slippage = slippage_points
        self._clock = clock
        self._login = login
        self._server = server
        self._ticks: dict[str, Tick] = {}
        self._positions: dict[int, Position] = {}
        self._deals: list[Deal] = []
        self._faults: deque[Fault] = deque()
        self._ids = itertools.count(1000)
        self._lock = threading.RLock()
        self._balance = Decimal("0")
        self._credit = Decimal("0")
        if balance > 0:
            self.deposit(balance, "initial demo balance")

    # -- test controls -----------------------------------------------------------

    def inject(self, fault: Fault) -> None:
        with self._lock:
            self._faults.append(fault)

    def set_tick(self, symbol: str, bid: Decimal, ask: Decimal) -> list[Deal]:
        """Publish a new price; returns any deals created by stops or targets."""
        if ask < bid:
            raise ValueError("ask must not be below bid")
        with self._lock:
            self._spec(symbol)
            self._ticks[symbol] = Tick(symbol, self._clock(), bid, ask)
            return self._trigger_stops(symbol)

    def deposit(self, amount: Decimal, comment: str = "deposit") -> Deal:
        if amount <= 0:
            raise ValueError("deposit must be positive")
        return self._balance_deal(DealType.BALANCE, amount, comment)

    def withdraw(self, amount: Decimal, comment: str = "withdrawal") -> Deal:
        if amount <= 0:
            raise ValueError("withdrawal amount must be positive")
        return self._balance_deal(DealType.BALANCE, -amount, comment)

    def add_credit(self, amount: Decimal, comment: str = "credit") -> Deal:
        return self._balance_deal(DealType.CREDIT, amount, comment)

    def accrue_swap(self, ticket: int, amount: Decimal) -> None:
        with self._lock:
            pos = self._positions[ticket]
            self._positions[ticket] = replace(pos, swap=money(pos.swap + amount))

    # -- BrokerPort -----------------------------------------------------------------

    def account_info(self) -> AccountInfo:
        with self._lock:
            floating = sum((self._floating(p) + p.swap for p in self._positions.values()),
                           Decimal("0"))
            margin = sum((self.calc_margin(p.side, p.symbol, p.volume, p.price_open)
                          for p in self._positions.values()), Decimal("0"))
            equity = money(self._balance + self._credit + floating)
            level = (equity / margin * 100).quantize(CENT) if margin > 0 else None
            return AccountInfo(
                login=self._login, server=self._server, currency=self._currency,
                trade_mode=AccountTradeMode.DEMO, balance=self._balance, credit=self._credit,
                equity=equity, margin=money(margin), free_margin=money(equity - margin),
                margin_level=level,
            )

    def symbol_spec(self, symbol: str) -> SymbolSpec:
        return self._spec(symbol)

    def tick(self, symbol: str) -> Tick:
        with self._lock:
            try:
                return self._ticks[symbol]
            except KeyError:
                raise BrokerError(f"no price yet for {symbol}") from None

    def positions(self, symbol: str | None = None) -> list[Position]:
        with self._lock:
            return [
                replace(p, profit=self._floating(p))
                for p in self._positions.values()
                if symbol is None or p.symbol == symbol
            ]

    def history_deals(self, start: datetime, end: datetime) -> list[Deal]:
        with self._lock:
            return [d for d in self._deals if start <= d.time < end]

    def calc_profit(self, side: Side, symbol: str, volume: Decimal, price_open: Decimal,
                    price_close: Decimal) -> Decimal:
        spec = self._spec(symbol)
        raw = (price_close - price_open) * spec.contract_size * volume * side.sign
        return money(self._to_account(raw, spec.profit_currency, spec, price_close))

    def calc_margin(self, side: Side, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        spec = self._spec(symbol)
        units = volume * spec.contract_size
        if spec.margin_currency == spec.base_currency and spec.base_currency != self._currency:
            # Margin in base currency: value the units at the symbol's own price.
            notional = self._to_account(units * price, spec.profit_currency, spec, price)
        else:
            notional = self._to_account(units, spec.margin_currency, spec, price)
        return money(notional / spec.leverage)

    def manual_trade(self, symbol: str, side: Side, volume: Decimal) -> OrderResult:
        """A trade placed by hand in the MT5 terminal: magic 0, no Carter rules applied."""
        with self._lock:
            spec = self._spec(symbol)
            try:
                check_volume(spec, volume)
            except GuardRefusal as exc:
                return OrderResult(exc.retcode, comment=str(exc))
            return self._execute(OrderRequest(symbol, side, volume, None, None, 0, "manual"),
                                 spec, self.tick(symbol), None)

    def order_send(self, request: OrderRequest) -> OrderResult:
        with self._lock:
            fault = self._faults.popleft() if self._faults else None
            if fault and fault.kind is FaultKind.TIMEOUT_BEFORE_SEND:
                raise BrokerTimeout("no reply from the trade server")
            if fault and fault.kind is FaultKind.REJECT:
                return OrderResult(fault.retcode, comment="injected rejection")
            spec = self._spec(request.symbol)
            tick = self.tick(request.symbol)
            try:
                check_request(spec, tick, request)
            except GuardRefusal as exc:
                return OrderResult(exc.retcode, comment=str(exc))
            return self._execute(request, spec, tick, fault)

    def _execute(self, request: OrderRequest, spec: SymbolSpec, tick: Tick,
                 fault: Fault | None) -> OrderResult:
        with self._lock:
            price = self._fill_price(spec, tick, request.side, opening=True)
            margin = self.calc_margin(request.side, request.symbol, request.volume, price)
            if margin > self.account_info().free_margin:
                return OrderResult(Retcode.NO_MONEY, comment="not enough free margin")
            ticket = next(self._ids)
            position = Position(
                ticket=ticket, symbol=request.symbol, side=request.side,
                volume=request.volume, price_open=price, sl=request.sl, tp=request.tp,
                magic=request.magic, comment=request.comment, time=self._clock(),
                swap=Decimal("0.00"), profit=Decimal("0.00"),
            )
            self._positions[ticket] = position
            deal = self._trade_deal(position, DealEntry.IN, price, Decimal("0.00"),
                                    DealReason.EXPERT, order=ticket)
            result = OrderResult(Retcode.DONE, order=ticket, deal=deal.ticket, position=ticket,
                                 volume=request.volume, price=price, comment=request.comment)
            if fault and fault.kind is FaultKind.TIMEOUT_AFTER_FILL:
                raise BrokerTimeout("the order was executed but the reply was lost")
            return result

    def modify_position(self, ticket: int, sl: Decimal | None,
                        tp: Decimal | None) -> OrderResult:
        with self._lock:
            pos = self._positions.get(ticket)
            if pos is None:
                return OrderResult(Retcode.POSITION_CLOSED, comment="position not found")
            spec = self._spec(pos.symbol)
            try:
                check_stops(spec, pos.side, self.tick(pos.symbol), sl, tp)
            except GuardRefusal as exc:
                return OrderResult(exc.retcode, comment=str(exc))
            self._positions[ticket] = replace(pos, sl=sl, tp=tp)
            return OrderResult(Retcode.DONE, position=ticket)

    def close_position(self, ticket: int, comment: str = "") -> OrderResult:
        with self._lock:
            pos = self._positions.get(ticket)
            if pos is None:
                return OrderResult(Retcode.POSITION_CLOSED, comment="position not found")
            spec = self._spec(pos.symbol)
            price = self._fill_price(spec, self.tick(pos.symbol), pos.side, opening=False)
            deal = self._close(pos, price, DealReason.EXPERT, comment)
            return OrderResult(Retcode.DONE, order=deal.order, deal=deal.ticket,
                               position=ticket, volume=pos.volume, price=price)

    # -- internals ---------------------------------------------------------------------

    def _spec(self, symbol: str) -> SymbolSpec:
        try:
            return self._specs[symbol]
        except KeyError:
            raise BrokerError(f"unknown symbol {symbol}") from None

    def _to_account(self, amount: Decimal, currency: str, spec: SymbolSpec,
                    own_price: Decimal) -> Decimal:
        if currency == self._currency:
            return amount
        # The symbol itself converts (e.g. USDJPY profit in JPY -> USD).
        if spec.base_currency == self._currency and spec.profit_currency == currency:
            return amount / own_price
        if spec.base_currency == currency and spec.profit_currency == self._currency:
            return amount * own_price
        direct = self._ticks.get(f"{currency}{self._currency}")
        if direct is not None:
            return amount * direct.mid
        inverse = self._ticks.get(f"{self._currency}{currency}")
        if inverse is not None:
            return amount / inverse.mid
        raise BrokerError(f"no price to convert {currency} into {self._currency}")

    def _fill_price(self, spec: SymbolSpec, tick: Tick, side: Side, *, opening: bool) -> Decimal:
        slip = spec.point * self._slippage
        buying = (side is Side.BUY) == opening
        return tick.ask + slip if buying else tick.bid - slip

    def _floating(self, pos: Position) -> Decimal:
        tick = self._ticks.get(pos.symbol)
        if tick is None:
            return Decimal("0.00")
        exit_price = tick.bid if pos.side is Side.BUY else tick.ask
        return self.calc_profit(pos.side, pos.symbol, pos.volume, pos.price_open, exit_price)

    def _commission_for(self, volume: Decimal) -> Decimal:
        return -money(self._commission * volume)

    def _trade_deal(self, pos: Position, entry: DealEntry, price: Decimal, profit: Decimal,
                    reason: DealReason, order: int, swap: Decimal = Decimal("0.00"),
                    comment: str = "") -> Deal:
        opening_side = pos.side if entry is DealEntry.IN else (
            Side.SELL if pos.side is Side.BUY else Side.BUY)
        commission = self._commission_for(pos.volume)
        deal = Deal(
            ticket=next(self._ids), order=order, position_id=pos.ticket, time=self._clock(),
            type=DealType.BUY if opening_side is Side.BUY else DealType.SELL, entry=entry,
            reason=reason, symbol=pos.symbol, volume=pos.volume, price=price,
            profit=profit, commission=commission, swap=swap, fee=Decimal("0.00"),
            magic=pos.magic, comment=comment or pos.comment,
        )
        self._deals.append(deal)
        self._balance = money(self._balance + profit + commission + swap)
        return deal

    def _close(self, pos: Position, price: Decimal, reason: DealReason, comment: str) -> Deal:
        profit = self.calc_profit(pos.side, pos.symbol, pos.volume, pos.price_open, price)
        del self._positions[pos.ticket]
        return self._trade_deal(pos, DealEntry.OUT, price, profit, reason, order=next(self._ids),
                                swap=pos.swap, comment=comment)

    def _trigger_stops(self, symbol: str) -> list[Deal]:
        tick = self._ticks[symbol]
        deals: list[Deal] = []
        for pos in [p for p in self._positions.values() if p.symbol == symbol]:
            trigger = tick.bid if pos.side is Side.BUY else tick.ask
            hit_sl = pos.sl is not None and (
                trigger <= pos.sl if pos.side is Side.BUY else trigger >= pos.sl)
            hit_tp = pos.tp is not None and (
                trigger >= pos.tp if pos.side is Side.BUY else trigger <= pos.tp)
            if hit_sl:
                # Fills at the current price, which after a gap is worse than the stop.
                deals.append(self._close(pos, trigger, DealReason.SL, f"[sl {pos.sl}]"))
            elif hit_tp:
                deals.append(self._close(pos, trigger, DealReason.TP, f"[tp {pos.tp}]"))
        return deals

    def _balance_deal(self, kind: DealType, amount: Decimal, comment: str) -> Deal:
        with self._lock:
            amount = money(amount)
            deal = Deal(
                ticket=next(self._ids), order=None, position_id=None, time=self._clock(),
                type=kind, entry=DealEntry.NONE, reason=DealReason.CLIENT, symbol=None,
                volume=Decimal("0"), price=Decimal("0"), profit=amount,
                commission=Decimal("0.00"), swap=Decimal("0.00"), fee=Decimal("0.00"),
                magic=0, comment=comment,
            )
            self._deals.append(deal)
            if kind is DealType.CREDIT:
                self._credit = money(self._credit + amount)
            else:
                self._balance = money(self._balance + amount)
            return deal
