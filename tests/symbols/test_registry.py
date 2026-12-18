from __future__ import annotations

from datetime import UTC, datetime

import pytest

from carter.security.rbac import PermissionDenied, Role
from carter.symbols.registry import ApprovalRefused, InMemorySymbolStore, SymbolRegistry, SymbolStatus
from carter.symbols.verify import verify_symbols
from tests.support import build_world
from tests.symbols.test_verify import NOW, by_name, source


def setup():  # type: ignore[no-untyped-def]
    w = build_world()
    registry = SymbolRegistry(InMemorySymbolStore(), w.auth._audit, w.clock)
    admin = w.auth.authenticate(w.sign_in(w.enrol("a@example.com", Role.ADMIN)).access_token)
    trader = w.auth.authenticate(w.sign_in(w.enrol("t@example.com", Role.TRADER)).access_token)
    adapter, mt5 = source()
    reports = by_name(verify_symbols(adapter, now=NOW))
    return w, registry, admin, trader, adapter, mt5, reports


def test_only_admin_approves_and_rejected_symbols_cannot_be_approved() -> None:
    w, registry, admin, trader, _, _, reports = setup()
    with pytest.raises(PermissionDenied):
        registry.decide(trader, reports["EURUSD"], True, "trader tries")
    with pytest.raises(ApprovalRefused, match="failed verification"):
        registry.decide(admin, reports["XAUUSD"], True, "approve gold anyway")
    with pytest.raises(ApprovalRefused, match="not found"):
        registry.decide(admin, reports["GBPUSD"], True, "approve missing")
    with pytest.raises(ApprovalRefused, match="reason"):
        registry.decide(admin, reports["EURUSD"], True, "ok")
    assert registry.tradable("EURUSD") is None
    record = registry.decide(admin, reports["EURUSD"], True, "reviewed the report")
    assert record.status is SymbolStatus.APPROVED and registry.tradable("EURUSD") == "EURUSD"
    registry.decide(admin, reports["XAUUSD"], False, "untradeable at $100")
    assert registry.tradable("XAUUSD") is None
    assert "symbol.approved" in w.actions() and "symbol.rejected" in w.actions()


def test_contract_change_pauses_the_symbol_with_an_alert() -> None:
    w, registry, admin, _, adapter, mt5, reports = setup()
    approved = {s.name: s for s in adapter.symbols()}
    registry.decide(admin, reports["EURUSD"], True, "reviewed the report")
    registry.decide(admin, reports["USDJPY"], True, "reviewed the report")
    assert registry.recheck({s.name: s for s in adapter.symbols()}) == []
    mt5.symbols["EURUSD"].volume_min = 0.1
    del mt5.symbols["USDJPY"]
    paused = registry.recheck({s.name: s for s in adapter.symbols()}, approved)
    assert paused == ["EURUSD", "USDJPY"]
    assert registry.tradable("EURUSD") is None and registry.tradable("USDJPY") is None
    events = [e for e in w.audit_store.events() if e.action == "symbol.paused"]
    assert events[0].details["changes"] == ["volume_min: 0.01 -> 0.10"]
    assert events[1].details["changes"] == ["symbol no longer offered"]
    assert all(e.details["alert"] is True for e in events)
    assert datetime.now(UTC) > NOW
