from __future__ import annotations

import copy
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from carter.gateway.fake_mt5 import FakeMt5
from carter.gateway.mt5_adapter import Credentials, Mt5Adapter
from carter.symbols.report import render_markdown
from carter.symbols.verify import Verdict, spec_differences, spec_hash, verify_symbols

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
T = NOW.timestamp()


def source(**ticks: tuple[float, float]) -> tuple[Mt5Adapter, FakeMt5]:
    mt5 = FakeMt5()
    defaults = {"EURUSD": (1.10000, 1.10010), "USDJPY": (150.000, 150.015),
                "XAUUSD": (2400.00, 2400.30)}
    defaults.update(ticks)
    mt5.ticks = {k: (b, a, T) for k, (b, a) in defaults.items()}
    adapter = Mt5Adapter(mt5)
    adapter.connect(Credentials(1, "pw", "Deriv-Demo"))
    return adapter, mt5


def by_name(reports):  # type: ignore[no-untyped-def]
    return {r.canonical: r for r in reports}


def test_eurusd_feasibility_at_100_and_95() -> None:
    adapter, _ = source()
    r = by_name(verify_symbols(adapter, now=NOW))["EURUSD"]
    assert r.verdict is Verdict.OK and r.broker_name == "EURUSD"
    f = r.feasibility
    assert f is not None and r.feasibility_at_95 is not None
    assert f.risk_budget == D("0.5000") and f.loss_per_pip_min_lot == D("0.1000")
    # ($0.50 - 2-point slippage allowance $0.02) / $0.10 per pip = 4.8 pips
    assert f.max_stop_pips == D("4.8")
    # ($0.475 - $0.02) / $0.10 = 4.55 -> 4.5 pips, always rounded down
    assert r.feasibility_at_95.max_stop_pips == D("4.5")
    assert f.spread_pips == D("1.0") and f.spread_share_of_budget == D("0.200")
    assert r.cross_check_difference == D("0")


def test_usdjpy_uses_the_brokers_tick_value() -> None:
    adapter, _ = source()
    r = by_name(verify_symbols(adapter, now=NOW))["USDJPY"]
    assert r.verdict is Verdict.OK
    assert r.feasibility is not None and r.feasibility.max_stop_pips == D("7.2")
    assert r.cross_check_difference is not None and r.cross_check_difference < D("0.02")


def test_gold_is_rejected_as_untradeable_at_100() -> None:
    adapter, _ = source()
    r = by_name(verify_symbols(adapter, now=NOW))["XAUUSD"]
    assert r.verdict is Verdict.REJECT
    assert any("untradeable at a $100 ledger" in i for i in r.issues)


def test_missing_instruments_are_rejected_not_assumed() -> None:
    adapter, _ = source()
    reports = by_name(verify_symbols(adapter, now=NOW))
    for name in ("GBPUSD", "USDCHF", "AUDUSD", "USDCAD", "NZDUSD"):
        assert reports[name].verdict is Verdict.REJECT and reports[name].broker_name is None


def test_account_type_suffix_selects_the_right_symbol() -> None:
    adapter, mt5 = source()
    zero = copy.copy(mt5.symbols["EURUSD"])
    zero.name = "EURUSD.0"
    mt5.symbols["EURUSD.0"] = zero
    mt5.ticks["EURUSD.0"] = (1.10005, 1.10005, T)
    assert by_name(verify_symbols(adapter, now=NOW))["EURUSD"].broker_name == "EURUSD"
    assert by_name(verify_symbols(adapter, now=NOW, name_suffix=".0"))["EURUSD"].broker_name \
        == "EURUSD.0"
    del mt5.symbols["EURUSD"]
    r = by_name(verify_symbols(adapter, now=NOW))["EURUSD"]
    assert r.verdict is Verdict.REJECT and "candidates: EURUSD.0" in r.issues[0]


def test_wide_spread_warns_and_stale_price_warns() -> None:
    adapter, mt5 = source(EURUSD=(1.10000, 1.10020))  # 2-pip spread = 40% of the budget
    r = by_name(verify_symbols(adapter, now=NOW))["EURUSD"]
    assert r.verdict is Verdict.WARNING and "40%" in r.warnings[0]
    mt5.ticks["USDJPY"] = (150.0, 150.015, T - 3600)
    r = by_name(verify_symbols(adapter, now=NOW))["USDJPY"]
    assert r.verdict is Verdict.WARNING and "3600 s old" in r.warnings[0]


def test_restricted_trading_bad_data_or_no_price_are_rejected() -> None:
    adapter, mt5 = source()
    mt5.symbols["EURUSD"].trade_mode = 3  # close only
    mt5.symbols["USDJPY"].trade_tick_value_loss = 0.3  # disagrees with MT5's own maths
    del mt5.ticks["XAUUSD"]
    reports = by_name(verify_symbols(adapter, now=NOW))
    assert "CLOSE_ONLY" in reports["EURUSD"].issues[0]
    assert any("disagrees" in i for i in reports["USDJPY"].issues)
    assert any("no price" in i for i in reports["XAUUSD"].issues)
    assert all(reports[n].verdict is Verdict.REJECT for n in ("EURUSD", "USDJPY", "XAUUSD"))


def test_fingerprint_ignores_moving_values_but_catches_contract_changes() -> None:
    adapter, mt5 = source()
    before = adapter.symbol_info("USDJPY")
    mt5.symbols["USDJPY"].trade_tick_value = 0.65  # moves with the exchange rate
    mt5.symbols["USDJPY"].trade_tick_value_loss = 0.65
    mt5.symbols["USDJPY"].swap_long = -9.0  # swap rates change often
    assert spec_hash(adapter.symbol_info("USDJPY")) == spec_hash(before)
    mt5.symbols["USDJPY"].volume_min = 0.1
    after = adapter.symbol_info("USDJPY")
    assert spec_hash(after) != spec_hash(before)
    assert spec_differences(before, after) == ["volume_min: 0.01 -> 0.10"]


def test_markdown_report() -> None:
    adapter, _ = source()
    text = render_markdown(verify_symbols(adapter, now=NOW), account="12345678 on Deriv-Demo",
                           generated_at=NOW, ledger=D("100"))
    assert "**2 OK, 0 with warnings, 6 rejected.**" in text
    assert "| EURUSD | EURUSD | OK | 0.01 | $0.1000 | 4.8 pips | 4.5 pips | 1.0 pips | 20% |" in text
    assert "untradeable" in text


@pytest.mark.parametrize("ledger,expected", [("200", "9.8"), ("50", "2.3")])
def test_feasibility_scales_with_the_ledger(ledger: str, expected: str) -> None:
    adapter, _ = source()
    r = by_name(verify_symbols(adapter, now=NOW, ledger=D(ledger)))["EURUSD"]
    assert r.feasibility is not None and r.feasibility.max_stop_pips == D(expected)
