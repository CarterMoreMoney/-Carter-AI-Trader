from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from carter.broker.models import Tick
from carter.gateway.fake_mt5 import FakeMt5
from carter.gateway.mt5_adapter import Credentials, Mt5Adapter
from carter.sync.clock import OffsetUnreliable, measure_server_offset

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)  # a Wednesday


def ticks(*ages_and_offsets: tuple[float, float]) -> list[Tick]:
    """(offset_hours, age_seconds) per symbol, as raw server-time ticks."""
    return [Tick(f"S{i}", NOW + timedelta(hours=off) - timedelta(seconds=age), D("1"), D("1"))
            for i, (off, age) in enumerate(ages_and_offsets)]


@pytest.mark.parametrize("hours", [0, 2, 3, -5, 5.5, -3.5])
def test_whole_and_half_hour_offsets(hours: float) -> None:
    assert measure_server_offset(ticks((hours, 1), (hours, 4)), NOW) == timedelta(hours=hours)


def test_small_feed_delay_is_absorbed() -> None:
    assert measure_server_offset(ticks((2, 50), (2, 70)), NOW) == timedelta(hours=2)


def test_one_symbol_is_not_enough() -> None:
    with pytest.raises(OffsetUnreliable, match="only 1 symbol"):
        measure_server_offset(ticks((2, 1), (2, 3600)), NOW)


def test_stale_prices_are_not_mistaken_for_an_offset() -> None:
    with pytest.raises(OffsetUnreliable, match="half-hour"):
        measure_server_offset(ticks((0, 600), (0, 610)), NOW)  # ten minutes old


def test_weekend_prices_are_refused() -> None:
    with pytest.raises(OffsetUnreliable):
        measure_server_offset(ticks((2, 2 * 86400), (2, 2 * 86400 + 5)), NOW)
    with pytest.raises(OffsetUnreliable, match="no prices"):
        measure_server_offset([], NOW)


def test_measure_through_the_adapter_then_use_it() -> None:
    mt5 = FakeMt5(server_offset_seconds=7200)
    mt5.ticks = {"EURUSD": (1.1, 1.1001, NOW.timestamp() - 2),
                 "USDJPY": (150.0, 150.015, NOW.timestamp() - 1)}
    raw = Mt5Adapter(mt5)  # no offset applied
    raw.connect(Credentials(1, "pw", "Deriv-Demo"))
    offset = measure_server_offset([raw.tick("EURUSD"), raw.tick("USDJPY")], NOW)
    assert offset == timedelta(hours=2)
    corrected = Mt5Adapter(mt5, server_offset=offset)
    corrected.connect(Credentials(1, "pw", "Deriv-Demo"))
    assert NOW - corrected.tick("USDJPY").time == timedelta(seconds=1)
