from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D

import pytest

from carter.broker.models import (
    AccountTradeMode,
    BrokerTimeout,
    DealEntry,
    DealReason,
    DealType,
    OrderRequest,
    Retcode,
    Side,
)
from carter.broker.simulated import Fault, FaultKind, SimulatedBroker
from carter.broker.specs import PLACEHOLDER_SPECS
from tests.support import ManualClock

MAGIC = 7001


def broker(**kwargs: object) -> tuple[SimulatedBroker, ManualClock]:
    clock = ManualClock()
    b = SimulatedBroker(PLACEHOLDER_SPECS, clock=clock, **kwargs)  # type: ignore[arg-type]
    b.set_tick("EURUSD", D("1.10000"), D("1.10010"))
    b.set_tick("USDJPY", D("150.000"), D("150.015"))
    b.set_tick("XAUUSD", D("2400.00"), D("2400.30"))
    return b, clock


def buy(symbol: str = "EURUSD", volume: str = "0.01", sl: str | None = "1.09960",
        tp: str | None = "1.10085") -> OrderRequest:
    return OrderRequest(symbol, Side.BUY, D(volume), D(sl) if sl else None,
                        D(tp) if tp else None, MAGIC, "C:test")


def test_account_is_always_demo() -> None:
    b, _ = broker()
    info = b.account_info()
    assert info.trade_mode is AccountTradeMode.DEMO
    assert info.balance == D("10000.00") and info.margin_level is None


def test_buy_fills_at_ask_and_sell_at_bid() -> None:
    b, _ = broker()
    r = b.order_send(buy())
    assert r.ok and r.price == D("1.10010")
    r2 = b.order_send(OrderRequest("USDJPY", Side.SELL, D("0.01"), D("150.200"), None, MAGIC))
    assert r2.ok and r2.price == D("150.000")


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        (buy(sl=None), Retcode.INVALID_STOPS),  # no stop-loss
        (buy(sl="1.10050"), Retcode.INVALID_STOPS),  # stop above the bid
        (buy(tp="1.09000"), Retcode.INVALID_STOPS),  # target below the bid
        (buy(volume="0.001"), Retcode.INVALID_VOLUME),  # below minimum
        (buy(volume="0.015"), Retcode.INVALID_VOLUME),  # not a step multiple
        (buy(volume="51"), Retcode.INVALID_VOLUME),  # above maximum
        (buy(sl="1.099605"), Retcode.INVALID_PRICE),  # off the tick grid
    ],
)
def test_invalid_orders_are_refused(request_: OrderRequest, code: Retcode) -> None:
    b, _ = broker()
    assert b.order_send(request_).retcode is code
    assert b.positions() == []


def test_sell_stop_must_include_the_spread() -> None:
    b, _ = broker()
    # 1.10005 is above the bid but below the ask: invalid for a SELL.
    r = b.order_send(OrderRequest("EURUSD", Side.SELL, D("0.01"), D("1.10005"), None, MAGIC))
    assert r.retcode is Retcode.INVALID_STOPS


def test_no_money() -> None:
    b, _ = broker(balance=D("1.00"))
    assert b.order_send(buy(volume="1.00")).retcode is Retcode.NO_MONEY


def test_buy_stop_triggers_on_bid_not_ask() -> None:
    b, _ = broker()
    b.order_send(buy(sl="1.09960", tp=None))
    # The bid stays above the stop (the ask is irrelevant for a BUY's stop): still open.
    assert b.set_tick("EURUSD", D("1.09961"), D("1.09971")) == []
    assert len(b.positions()) == 1
    deals = b.set_tick("EURUSD", D("1.09960"), D("1.09970"))
    assert len(deals) == 1 and deals[0].reason is DealReason.SL
    assert deals[0].price == D("1.09960")
    assert deals[0].profit == D("-0.50")  # 5 pips from the 1.10010 fill at 0.01 lots


def test_sell_stop_triggers_on_ask() -> None:
    b, _ = broker()
    b.order_send(OrderRequest("EURUSD", Side.SELL, D("0.01"), D("1.10060"), None, MAGIC))
    assert b.set_tick("EURUSD", D("1.10055"), D("1.10059")) == []
    deals = b.set_tick("EURUSD", D("1.10050"), D("1.10060"))
    assert deals[0].reason is DealReason.SL and deals[0].price == D("1.10060")
    assert deals[0].profit == D("-0.60")  # fill 1.10000 bid, closed at 1.10060 ask


def test_gap_fills_beyond_the_stop() -> None:
    b, _ = broker()
    b.order_send(buy(sl="1.09960", tp=None))
    deals = b.set_tick("EURUSD", D("1.09810"), D("1.09820"))  # 15 pips through the stop
    assert deals[0].price == D("1.09810")
    assert deals[0].profit == D("-2.00")  # planned -0.50, actual -2.00: a 4x overrun


def test_take_profit_pays_k_times_r() -> None:
    b, _ = broker()
    b.order_send(buy(sl="1.09960", tp="1.10085"))  # R = 5 pips from 1.10010, TP = 1.5R
    deals = b.set_tick("EURUSD", D("1.10085"), D("1.10095"))
    assert deals[0].reason is DealReason.TP and deals[0].profit == D("0.75")


def test_profit_calculation_across_currencies() -> None:
    b, _ = broker()
    assert b.calc_profit(Side.BUY, "EURUSD", D("0.01"), D("1.10000"), D("1.10050")) == D("0.50")
    # USDJPY: 10 pips at 0.01 lots = 100 JPY = about $0.67 at 150
    assert b.calc_profit(Side.BUY, "USDJPY", D("0.01"), D("150.000"), D("150.100")) == D("0.67")
    # XAUUSD: a $1 move on 0.01 lots (1 ounce) = $1
    assert b.calc_profit(Side.SELL, "XAUUSD", D("0.01"), D("2400.00"), D("2401.00")) == D("-1.00")


def test_realised_profit_matches_calc_profit() -> None:
    b, _ = broker()
    r = b.order_send(OrderRequest("USDJPY", Side.BUY, D("0.02"), D("149.500"), None, MAGIC))
    b.set_tick("USDJPY", D("150.420"), D("150.435"))
    expected = b.calc_profit(Side.BUY, "USDJPY", D("0.02"), r.price, D("150.420"))  # type: ignore[arg-type]
    close = b.close_position(r.position)  # type: ignore[arg-type]
    deal = [d for d in b.history_deals(b._clock() - timedelta(days=1), b._clock() + timedelta(1))
            if d.ticket == close.deal][0]
    assert deal.profit == expected and deal.entry is DealEntry.OUT


def test_equity_margin_and_margin_level() -> None:
    b, _ = broker(balance=D("100.00"))
    b.order_send(buy(volume="0.01"))
    info = b.account_info()
    # Margin: 0.01 x 100,000 EUR at 1.10010 = $1,100.10 notional / 500 leverage = $2.20
    assert info.margin == D("2.20")
    assert info.equity == D("99.90")  # floating loss of the 1-pip spread
    assert info.margin_level == (info.equity / info.margin * 100).quantize(D("0.01"))


def test_commission_and_swap_reach_the_deals_and_balance() -> None:
    b, _ = broker(commission_per_lot_per_side=D("3.00"))
    r = b.order_send(buy(volume="0.10", sl="1.09900", tp=None))
    b.accrue_swap(r.position, D("-0.07"))  # type: ignore[arg-type]
    b.set_tick("EURUSD", D("1.10110"), D("1.10120"))
    b.close_position(r.position)  # type: ignore[arg-type]
    trade_deals = [d for d in b._deals if d.type in (DealType.BUY, DealType.SELL)]
    assert [d.commission for d in trade_deals] == [D("-0.30"), D("-0.30")]
    assert trade_deals[1].swap == D("-0.07") and trade_deals[1].profit == D("10.00")
    assert b.account_info().balance == D("10000.00") - D("0.60") - D("0.07") + D("10.00")


def test_balance_and_credit_operations_are_deals() -> None:
    b, _ = broker(balance=D("100.00"))
    b.deposit(D("50"))
    b.withdraw(D("20"))
    b.add_credit(D("5"))
    info = b.account_info()
    assert info.balance == D("130.00") and info.credit == D("5.00")
    kinds = [(d.type, d.profit) for d in b._deals]
    assert kinds == [(DealType.BALANCE, D("100.00")), (DealType.BALANCE, D("50.00")),
                     (DealType.BALANCE, D("-20.00")), (DealType.CREDIT, D("5.00"))]


def test_fault_timeout_after_fill_leaves_a_position() -> None:
    b, _ = broker()
    b.inject(Fault(FaultKind.TIMEOUT_AFTER_FILL))
    with pytest.raises(BrokerTimeout):
        b.order_send(buy())
    assert len(b.positions()) == 1  # the order really happened: reconciliation must find it


def test_fault_timeout_before_send_leaves_nothing() -> None:
    b, _ = broker()
    b.inject(Fault(FaultKind.TIMEOUT_BEFORE_SEND))
    with pytest.raises(BrokerTimeout):
        b.order_send(buy())
    assert b.positions() == []


def test_fault_rejection() -> None:
    b, _ = broker()
    b.inject(Fault(FaultKind.REJECT, Retcode.REQUOTE))
    assert b.order_send(buy()).retcode is Retcode.REQUOTE
    assert b.order_send(buy()).ok  # one-shot


def test_modify_cannot_remove_the_stop() -> None:
    b, _ = broker()
    r = b.order_send(buy())
    assert b.modify_position(r.position, None, None).retcode is Retcode.INVALID_STOPS  # type: ignore[arg-type]
    assert b.modify_position(r.position, D("1.09980"), None).ok  # type: ignore[arg-type]


def test_history_window() -> None:
    b, clock = broker()
    clock.advance(seconds=1)  # after the opening deposit
    start = clock.now
    b.order_send(buy())
    clock.advance(hours=1)
    b.deposit(D("1"))
    assert len(b.history_deals(start, start + timedelta(minutes=30))) == 1
