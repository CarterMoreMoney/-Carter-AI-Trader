from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest

from carter.broker.models import AccountTradeMode
from carter.ops import preflight as pf
from carter.ops.preflight import CheckResult, run_checks
from carter.trading_state import InMemoryTradingStateStore, KillSwitch

WED = datetime(2026, 12, 16, 12, tzinfo=UTC)


def test_any_failed_or_crashing_required_check_fails_the_run() -> None:
    def boom() -> CheckResult:
        raise RuntimeError("gateway unreachable")

    report = run_checks([
        ("ok", lambda: CheckResult("ok", True, "fine"), True),
        ("optional", lambda: CheckResult("optional", False, "off"), False),
        ("crash", boom, True),
    ])
    assert not report.passed
    assert [r.name for r in report.failures()] == ["crash"]
    assert "check crashed: gateway unreachable" in report.render()
    assert "[warn] optional" in report.render()
    ok = run_checks([("a", lambda: CheckResult("a", True, "x"), True),
                     ("b", lambda: CheckResult("b", False, "y"), False)])
    assert ok.passed


@pytest.mark.parametrize(("when", "open_"), [
    (datetime(2026, 12, 16, 12, tzinfo=UTC), True),   # Wednesday
    (datetime(2026, 12, 18, 20, 59, tzinfo=UTC), True),  # Friday before close
    (datetime(2026, 12, 18, 21, 0, tzinfo=UTC), False),  # Friday close
    (datetime(2026, 12, 19, 12, tzinfo=UTC), False),  # Saturday
    (datetime(2026, 12, 20, 21, 59, tzinfo=UTC), False),  # Sunday before open
    (datetime(2026, 12, 20, 22, 0, tzinfo=UTC), True),  # Sunday open
])
def test_fx_market_hours(when: datetime, open_: bool) -> None:
    assert pf.fx_market_open(when) is open_


def test_w32tm_offset_parsing_and_clock_check() -> None:
    out = ("Tracking time.windows.com [20.101.57.9:123].\nCollecting 1 samples.\n"
           "The current time is 18/12/2026 12:00:00.\n12:00:00, +00.0123456s\n")
    assert pf.parse_w32tm_offset(out) == pytest.approx(0.0123456)
    assert pf.check_clock(lambda: 0.4).ok
    assert not pf.check_clock(lambda: -3.2).ok
    with pytest.raises(ValueError):
        pf.parse_w32tm_offset("error: the computer did not resync")


class FakeClient:
    def __init__(self) -> None:
        self.up, self.connected, self.algo = True, True, False
        self.mode = AccountTradeMode.DEMO
        self.positions_list: list[SimpleNamespace] = []
        self.tick_age = timedelta(seconds=5)

    def health(self) -> bool:
        return self.up

    def terminal_status(self) -> SimpleNamespace:
        return SimpleNamespace(connected=self.connected, trade_allowed=self.algo, build=4755)

    def account_info(self) -> SimpleNamespace:
        return SimpleNamespace(login=123, server="Deriv-Demo", trade_mode=self.mode,
                               trade_allowed=True)

    def tick(self, symbol: str) -> SimpleNamespace:
        return SimpleNamespace(time=WED - self.tick_age)

    def positions(self) -> list[SimpleNamespace]:
        return self.positions_list


def test_gateway_account_and_price_checks() -> None:
    c = FakeClient()
    assert pf.check_gateway(c).ok  # type: ignore[arg-type]
    c.connected = False
    assert "not connected" in pf.check_gateway(c).detail  # type: ignore[arg-type]
    assert pf.check_account(c, 123, "Deriv-Demo").ok  # type: ignore[arg-type]
    assert not pf.check_account(c, 999, "Deriv-Demo").ok  # type: ignore[arg-type]
    c.mode = AccountTradeMode.REAL
    assert not pf.check_account(c, 123, "Deriv-Demo").ok  # type: ignore[arg-type]
    assert not pf.check_algo_trading(c).ok  # type: ignore[arg-type]
    assert pf.check_prices(c, ["EURUSD"], WED).ok  # type: ignore[arg-type]
    c.tick_age = timedelta(minutes=5)
    assert not pf.check_prices(c, ["EURUSD"], WED).ok  # type: ignore[arg-type]
    saturday = datetime(2026, 12, 19, 12, tzinfo=UTC)
    assert "market closed" in pf.check_prices(c, ["EURUSD"], saturday).detail  # type: ignore[arg-type]


def test_unprotected_positions_kill_switch_and_disk(tmp_path: Path) -> None:
    c = FakeClient()
    c.positions_list = [SimpleNamespace(ticket=1, magic=7001, sl=D("1.09")),
                        SimpleNamespace(ticket=2, magic=0, sl=None)]  # manual: ignored
    assert pf.check_stops(c, frozenset({7001})).ok  # type: ignore[arg-type]
    c.positions_list.append(SimpleNamespace(ticket=3, magic=7002, sl=None))
    assert "[3]" in pf.check_stops(c, frozenset({7001, 7002})).detail  # type: ignore[arg-type]
    store = InMemoryTradingStateStore()
    assert pf.check_kill_switch(store).ok
    store.save(replace(store.get(), kill_switch=KillSwitch.HALT, reason="drill"))
    assert "HALT (drill)" in pf.check_kill_switch(store).detail
    assert pf.check_disk(tmp_path).detail.endswith("(minimum 5 GB)")
