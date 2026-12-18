"""End-to-end: engine client -> signed HTTP -> gateway -> adapter -> fake MT5 (runs in CI)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

pytestmark = pytest.mark.api

# Plain imports on purpose: missing packages must fail, not skip.
from fastapi.testclient import TestClient  # noqa: E402

from carter.broker.models import BrokerUnavailable, OrderRequest, Side  # noqa: E402
from carter.gateway.client import GatewayClient, GatewayReadOnly, GatewayRefused  # noqa: E402
from carter.gateway.fake_mt5 import FakeMt5, deal  # noqa: E402
from carter.gateway.mt5_adapter import Credentials, Mt5Adapter  # noqa: E402
from carter.gateway.server import create_gateway_app  # noqa: E402
from carter.gateway.signing import generate_key  # noqa: E402

KEY = generate_key()
NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)


def setup(clock_skew: float = 0) -> tuple[GatewayClient, TestClient, FakeMt5]:
    mt5 = FakeMt5()
    adapter = Mt5Adapter(mt5)
    adapter.connect(Credentials(1, "pw-demo-only", "Deriv-Demo"))
    app = create_gateway_app(adapter, KEY, clock=lambda: NOW.timestamp())
    http = TestClient(app)
    client = GatewayClient("http://testserver", KEY, http=http,
                           clock=lambda: NOW.timestamp() + clock_skew)
    return client, http, mt5


def test_reads_round_trip_with_exact_values() -> None:
    client, _, mt5 = setup()
    mt5.ticks["EURUSD"] = (1.10001, 1.10011, NOW.timestamp())
    mt5.deals = [deal(1, NOW.timestamp(), commission=-0.03),
                 deal(2, NOW.timestamp() + 5, type=2, magic=0, profit=100.0, symbol="")]
    assert client.health()
    assert client.account_info().balance == D("10000.00")
    assert client.terminal_status().connected is True
    assert client.symbol_info("EURUSD").point == D("0.00001")
    assert len(client.symbols()) == 3
    assert client.tick("EURUSD").ask == D("1.10011")
    got = client.history_deals(NOW - timedelta(minutes=1), NOW + timedelta(minutes=1))
    assert [d.ticket for d in got] == [1, 2] and got[0].commission == D("-0.03")
    assert client.positions() == []
    assert client.calc_profit(Side.BUY, "EURUSD", D("0.01"), D("1.10010"), D("1.09960")) == \
        D("-0.50")
    assert client.calc_margin(Side.BUY, "EURUSD", D("0.01"), D("1.10010")) > 0


def test_unsigned_and_replayed_requests_are_refused() -> None:
    client, http, _ = setup()
    assert http.get("/account").status_code == 401
    assert http.get("/health").status_code == 200  # the only unsigned route
    stale, _, _ = setup(clock_skew=-60)
    with pytest.raises(GatewayRefused, match="401"):
        stale.account_info()
    wrong_key = GatewayClient("http://testserver", generate_key(), http=http,
                              clock=lambda: NOW.timestamp())
    with pytest.raises(GatewayRefused, match="401"):
        wrong_key.account_info()


def test_there_is_no_way_to_trade_through_the_gateway() -> None:
    client, http, mt5 = setup()
    for path in ("/orders", "/order", "/positions/1/close", "/positions/1"):
        assert http.post(path).status_code in (401, 404, 405)
    with pytest.raises(GatewayReadOnly):
        client.order_send(OrderRequest("EURUSD", Side.BUY, D("0.01"), D("1.09"), None, 7001))
    with pytest.raises(GatewayReadOnly):
        client.close_position(1)
    assert not any(c[0].startswith("order_send") for c in mt5.calls)


def test_real_account_and_mt5_outage_reach_the_engine_clearly() -> None:
    client, _, mt5 = setup()
    mt5.trade_mode = 2
    with pytest.raises(GatewayRefused, match="403"):
        client.account_info()
    mt5.trade_mode = 0
    mt5.shutdown()  # terminal gone
    with pytest.raises(BrokerUnavailable, match="IPC"):
        client.account_info()


def test_history_window_is_bounded() -> None:
    client, _, _ = setup()
    with pytest.raises(GatewayRefused, match="422"):
        client.history_deals(NOW - timedelta(days=400), NOW)
