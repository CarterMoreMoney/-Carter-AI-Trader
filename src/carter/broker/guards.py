"""Carter's own order rules, checked before anything reaches a broker.

These sit on top of the broker's rules: a request can be valid for MT5 and
still be refused here (for example, an order without a stop-loss).
"""

from __future__ import annotations

from decimal import Decimal

from carter.broker.models import OrderRequest, Retcode, Side, SymbolSpec, Tick


class GuardRefusal(Exception):
    def __init__(self, retcode: Retcode, message: str) -> None:
        super().__init__(message)
        self.retcode = retcode


def check_volume(spec: SymbolSpec, volume: Decimal) -> None:
    if volume < spec.volume_min or volume > spec.volume_max:
        raise GuardRefusal(Retcode.INVALID_VOLUME, f"volume {volume} outside "
                           f"{spec.volume_min}-{spec.volume_max}")
    if (volume - spec.volume_min) % spec.volume_step != 0:
        raise GuardRefusal(Retcode.INVALID_VOLUME, f"volume {volume} is not a multiple of "
                           f"step {spec.volume_step}")


def check_stops(spec: SymbolSpec, side: Side, tick: Tick, sl: Decimal | None,
                tp: Decimal | None) -> None:
    if sl is None:
        raise GuardRefusal(Retcode.INVALID_STOPS, "a stop-loss is mandatory")
    # A BUY's stop and target trigger on the bid; a SELL's on the ask.
    reference = tick.bid if side is Side.BUY else tick.ask
    min_distance = spec.point * spec.stops_level_points
    if side is Side.BUY:
        if not sl < reference - min_distance:
            raise GuardRefusal(Retcode.INVALID_STOPS, "BUY stop-loss must be below the bid")
        if tp is not None and not tp > reference + min_distance:
            raise GuardRefusal(Retcode.INVALID_STOPS, "BUY take-profit must be above the bid")
    else:
        if not sl > reference + min_distance:
            raise GuardRefusal(Retcode.INVALID_STOPS, "SELL stop-loss must be above the ask")
        if tp is not None and not tp < reference - min_distance:
            raise GuardRefusal(Retcode.INVALID_STOPS, "SELL take-profit must be below the ask")
    for price in (sl, tp):
        if price is not None and price % spec.tick_size != 0:
            raise GuardRefusal(Retcode.INVALID_PRICE, f"price {price} is not on the tick grid")


def check_request(spec: SymbolSpec, tick: Tick, request: OrderRequest) -> None:
    if not spec.trade_allowed:
        raise GuardRefusal(Retcode.TRADE_DISABLED, f"{spec.name} is not tradable")
    if request.magic <= 0:
        raise GuardRefusal(Retcode.INVALID, "every Carter order needs a magic number")
    if len(request.comment) > 31:
        raise GuardRefusal(Retcode.INVALID, "order comment longer than 31 characters")
    check_volume(spec, request.volume)
    check_stops(spec, request.side, tick, request.sl, request.tp)
