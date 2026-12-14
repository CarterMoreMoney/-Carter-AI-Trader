from __future__ import annotations

import pytest

from carter.config import TradingMode
from carter.security.rbac import PermissionDenied, Role
from carter.trading_state import KillSwitch, Refused
from tests.support import World, build_world


def _principal(w: World, email: str, role: Role):  # type: ignore[no-untyped-def]
    e = w.enrol(email, role)
    return w.auth.authenticate(w.sign_in(e).access_token)


def test_defaults_are_safe() -> None:
    w = build_world()
    viewer = _principal(w, "v@example.com", Role.VIEWER)
    s = w.trading.get(viewer)
    assert (s.mode, s.autotrade_enabled, s.kill_switch) == (
        TradingMode.SIMULATION, False, KillSwitch.OFF)


def test_live_mode_is_refused_even_for_admin_and_audited() -> None:
    w = build_world()
    admin = _principal(w, "a@example.com", Role.ADMIN)
    with pytest.raises(Refused, match="LIVE"):
        w.trading.set_mode(admin, TradingMode.LIVE, "please go live")
    refused = [e for e in w.audit_store.events() if e.action == "trading.refused"]
    assert refused[0].details["alert"] is True
    assert w.trading.set_mode(admin, TradingMode.DEMO, "phase 2 testing").mode is TradingMode.DEMO


def test_autotrade_cannot_be_enabled() -> None:
    w = build_world()
    trader = _principal(w, "t@example.com", Role.TRADER)
    with pytest.raises(Refused, match="automated trading"):
        w.trading.set_autotrade(trader, True, "start trading")
    assert w.trading.set_autotrade(trader, False, "keep it off").autotrade_enabled is False


def test_roles_are_enforced_and_denials_audited() -> None:
    w = build_world()
    viewer = _principal(w, "v@example.com", Role.VIEWER)
    trader = _principal(w, "t@example.com", Role.TRADER)
    with pytest.raises(PermissionDenied):
        w.trading.trigger_kill_switch(viewer, KillSwitch.HALT, "viewer tries")
    with pytest.raises(PermissionDenied):
        w.trading.set_mode(trader, TradingMode.DEMO, "trader tries")
    with pytest.raises(PermissionDenied):
        w.trading.reset_kill_switch(trader, "trader tries reset")
    assert w.actions().count("trading.permission_denied") == 3


def test_kill_switch_escalates_and_only_admin_resets() -> None:
    w = build_world()
    trader = _principal(w, "t@example.com", Role.TRADER)
    admin = _principal(w, "a@example.com", Role.ADMIN)
    assert w.trading.trigger_kill_switch(trader, KillSwitch.FLATTEN, "market chaos").kill_switch \
        is KillSwitch.FLATTEN
    # A later HALT does not downgrade FLATTEN.
    assert w.trading.trigger_kill_switch(trader, KillSwitch.HALT, "again").kill_switch \
        is KillSwitch.FLATTEN
    assert w.trading.reset_kill_switch(admin, "reviewed, safe").kill_switch is KillSwitch.OFF


def test_reason_is_required() -> None:
    w = build_world()
    trader = _principal(w, "t@example.com", Role.TRADER)
    with pytest.raises(Refused, match="reason"):
        w.trading.trigger_kill_switch(trader, KillSwitch.HALT, "  ")
