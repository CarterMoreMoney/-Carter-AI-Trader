"""Measure the broker server clock's offset from UTC.

MT5 reports times in the trade server's own clock. Carter stores everything in
UTC, so the gateway needs that offset. It is measured, not assumed: read
fresh prices with no offset applied, compare with the (NTP-synchronised)
Windows clock, and round to the nearest 30 minutes, since server offsets are
whole or half hours.

A stale price could masquerade as an offset, so the measurement needs at least
two symbols whose prices agree within two minutes, and the leftover after
rounding must also be under two minutes. Otherwise it refuses to guess (for
example on a weekend, when prices are not moving).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from carter.broker.models import Tick

STEP = timedelta(minutes=30)
TOLERANCE = timedelta(minutes=2)
MAX_OFFSET = timedelta(hours=14)
MIN_AGREEING_SYMBOLS = 2


class OffsetUnreliable(Exception):
    pass


def measure_server_offset(raw_ticks: Sequence[Tick], now_utc: datetime) -> timedelta:
    """``raw_ticks`` must be read with no offset applied (server time labelled as UTC)."""
    if not raw_ticks:
        raise OffsetUnreliable("no prices to measure from")
    freshest = max(t.time for t in raw_ticks)
    agreeing = [t for t in raw_ticks if freshest - t.time <= TOLERANCE]
    if len(agreeing) < MIN_AGREEING_SYMBOLS:
        raise OffsetUnreliable(
            f"only {len(agreeing)} symbol(s) have current prices; need {MIN_AGREEING_SYMBOLS} "
            "(is the market closed?)"
        )
    raw = freshest - now_utc
    rounded = STEP * round(raw / STEP)
    if abs(raw - rounded) > TOLERANCE:
        raise OffsetUnreliable(
            f"prices are {abs(raw - rounded)} away from any half-hour offset; "
            "the feed may be stale or the Windows clock wrong"
        )
    if abs(rounded) > MAX_OFFSET:
        raise OffsetUnreliable(f"measured offset {rounded} is outside +/-14 hours")
    return rounded
