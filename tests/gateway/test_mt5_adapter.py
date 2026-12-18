from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from carter.broker.models import (
    AccountTradeMode,
    BrokerUnavailable,
    DealEntry,
    DealReason,
    DealType,
    Side,
)
from carter.gateway import fake_mt5
from carter.gateway.fake_mt5 import FakeMt5, deal
from carter.gateway.models import SymbolTradeMode
from carter.gateway.mt5_adapter import (
    Credentials,
    Mt5Adapter,
    RealAccountRefused,
    UnknownMt5Code,
)

CREDS = Credentials(12345678, "s3cret-demo-password", "Deriv-Demo")
UTC_NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
OFFSET = 2 * 3600  # server clock two hours ahead of UTC


def connected(**kwargs: object) -> tuple[Mt5Adapter, FakeMt5]:
    mt5 = FakeMt5(server_offset_seconds=OFFSET, **kwargs)  # type: ignore[arg-type]
    adapter = Mt5Adapter(mt5, server_offset=timedelta(seconds=OFFSET))
    adapter.connect(CREDS)
    return adapter, mt5


def test_connects_to_a_demo_account_and_never_logs_the_password() -> None:
    adapter, mt5 = connected()
    info = adapter.account_info()
    assert info.trade_mode is AccountTradeMode.DEMO
    assert info.balance == D("10000.00") and info.equity == D("9999.70")
    init = next(c for c in mt5.calls if c[0] == "initialize")
    assert "password" not in init[2] and init[2]["portable"] is True
    assert "s3cret" not in repr(CREDS)


@pytest.mark.parametrize("mode", [1, 2])  # contest and real
def test_any_non_demo_account_is_refused_and_disconnected(mode: int) -> None:
    mt5 = FakeMt5(trade_mode=mode)
    with pytest.raises(RealAccountRefused, match="demo accounts only"):
        Mt5Adapter(mt5).connect(CREDS)
    assert ("shutdown", (), {}) in mt5.calls


def test_switching_to_a_real_account_later_is_caught_on_every_read() -> None:
    adapter, mt5 = connected()
    mt5.trade_mode = 2
    for read in (adapter.account_info, adapter.symbols, adapter.positions,
                 lambda: adapter.tick("EURUSD"), lambda: adapter.symbol_info("EURUSD")):
        with pytest.raises(RealAccountRefused):
            read()


def test_failed_login_is_reported() -> None:
    with pytest.raises(BrokerUnavailable, match="Authorization failed"):
        Mt5Adapter(FakeMt5(initialize_ok=False)).connect(CREDS)


def test_symbol_specs_are_exact_decimals() -> None:
    adapter, _ = connected()
    eur = adapter.symbol_info("EURUSD")
    assert eur.point == D("0.00001") and eur.tick_size == D("0.00001")
    assert eur.volume_min == D("0.01") and eur.volume_step == D("0.01")
    assert eur.contract_size == D("100000.0000")
    assert eur.trade_mode is SymbolTradeMode.FULL
    assert eur.path == "Forex\\Major\\EURUSD"
    jpy = adapter.symbol_info("USDJPY")
    assert jpy.point == D("0.001") and jpy.tick_value == D("0.6667000000")
    assert {s.name for s in adapter.symbols()} == {"EURUSD", "USDJPY", "XAUUSD"}
    with pytest.raises(BrokerUnavailable, match="not found"):
        adapter.symbol_info("NOPE")


def test_ticks_are_converted_to_utc_and_exact_prices() -> None:
    adapter, mt5 = connected()
    mt5.ticks["EURUSD"] = (1.10001, 1.10011, UTC_NOW.timestamp())
    tick = adapter.tick("EURUSD")
    assert tick.time == UTC_NOW  # server time minus the two-hour offset
    assert (tick.bid, tick.ask) == (D("1.10001"), D("1.10011"))


def test_deals_map_types_window_and_offset() -> None:
    adapter, mt5 = connected()
    t = UTC_NOW.timestamp() + OFFSET  # deal times arrive in server time
    mt5.deals = [
        deal(101, t, type=0, entry=0, commission=-0.03),
        deal(102, t + 60, type=1, entry=1, profit=-0.6, commission=-0.03, swap=-0.21,
             reason=4, position_id=101),
        deal(103, t + 120, type=2, magic=0, profit=250.0, symbol=""),
        deal(104, t + 7200, type=0),  # outside the requested window
    ]
    got = adapter.history_deals(UTC_NOW, UTC_NOW + timedelta(hours=1))
    assert [d.ticket for d in got] == [101, 102, 103]
    assert got[0].time == UTC_NOW and got[0].entry is DealEntry.IN
    assert got[1].reason is DealReason.SL and got[1].profit == D("-0.60")
    assert got[1].swap == D("-0.21") and got[1].position_id == 101
    assert got[2].type is DealType.BALANCE and got[2].entry is DealEntry.NONE
    assert got[2].symbol is None
    # MT5 is asked in server time
    asked = next(c for c in mt5.calls if c[0] == "history_deals_get")[1]
    assert asked[0] == (UTC_NOW + timedelta(seconds=OFFSET)).replace(tzinfo=UTC)


def test_unknown_deal_type_is_never_guessed() -> None:
    adapter, mt5 = connected()
    mt5.deals = [deal(201, UTC_NOW.timestamp() + OFFSET, type=13)]  # cancelled buy
    with pytest.raises(UnknownMt5Code, match="deal type code 13"):
        adapter.history_deals(UTC_NOW - timedelta(hours=1), UTC_NOW + timedelta(hours=1))


def test_positions_rates_and_calculations() -> None:
    from types import SimpleNamespace

    adapter, mt5 = connected()
    mt5.positions = [SimpleNamespace(
        ticket=55, symbol="EURUSD", type=1, volume=0.01, price_open=1.1, sl=1.1005, tp=0.0,
        magic=7001, comment="C:a1", time=int(UTC_NOW.timestamp() + OFFSET), swap=0.0,
        profit=-0.12)]
    [pos] = adapter.positions()
    assert pos.side is Side.SELL and pos.sl == D("1.10050") and pos.tp is None
    assert pos.time == UTC_NOW and pos.profit == D("-0.12")
    mt5.rates["EURUSD"] = [{"time": int(UTC_NOW.timestamp() + OFFSET), "open": 1.1,
                            "high": 1.1002, "low": 1.0999, "close": 1.10015,
                            "tick_volume": 120, "spread": 8}]
    [candle] = adapter.rates("EURUSD", "M5", 10)
    assert candle.time == UTC_NOW and candle.close == D("1.10015") and candle.spread_points == 8
    with pytest.raises(ValueError):
        adapter.rates("EURUSD", "W1", 10)
    assert adapter.calc_profit(Side.BUY, "EURUSD", D("0.01"), D("1.10010"), D("1.09960")) == \
        D("-0.50")
    assert adapter.calc_profit(Side.BUY, "USDJPY", D("0.01"), D("150.000"), D("150.100")) == \
        D("0.67")
    assert fake_mt5.TIMEFRAME_M5 == 5
