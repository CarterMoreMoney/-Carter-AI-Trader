"""Trading mode, auto-trading switch and kill switch, with permission checks.

In this release only SIMULATION and DEMO modes exist, and auto-trading cannot be
switched on. Attempts are refused and recorded in the audit log.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from carter.audit.log import ActorType, AuditWriter
from carter.config import LIVE_TRADING_SUPPORTED, TradingMode
from carter.security.auth import Principal
from carter.security.rbac import Permission, PermissionDenied, require


class KillSwitch(StrEnum):
    OFF = "OFF"
    HALT = "HALT"
    FLATTEN = "FLATTEN"


@dataclass(frozen=True)
class TradingState:
    mode: TradingMode = TradingMode.SIMULATION
    autotrade_enabled: bool = False
    kill_switch: KillSwitch = KillSwitch.OFF
    reason: str | None = None
    changed_by: str = "system"
    changed_at: datetime | None = None


class TradingStateStore(Protocol):
    def get(self) -> TradingState: ...
    def save(self, state: TradingState) -> None: ...


class InMemoryTradingStateStore:
    def __init__(self) -> None:
        self._state = TradingState()
        self._lock = threading.Lock()

    def get(self) -> TradingState:
        with self._lock:
            return self._state

    def save(self, state: TradingState) -> None:
        with self._lock:
            self._state = state


class Refused(Exception):
    """A permitted user asked for something the system will not do."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _check_reason(reason: str) -> str:
    reason = reason.strip()
    if len(reason) < 5:
        raise Refused("a reason of at least 5 characters is required")
    return reason


class TradingStateService:
    def __init__(self, store: TradingStateStore, audit: AuditWriter,
                 clock: Callable[[], datetime] = _utcnow) -> None:
        self._store = store
        self._audit = audit
        self._clock = clock

    def _guard(self, who: Principal, permission: Permission, action: str) -> None:
        try:
            require(who.roles, permission)
        except PermissionDenied:
            self._audit.record(actor_type=ActorType.USER, actor_id=who.email,
                               action="trading.permission_denied", entity="trading_state",
                               details={"attempted": action, "permission": permission.value})
            raise

    def _change(self, who: Principal, action: str, new: TradingState,
                old: TradingState, **details: object) -> TradingState:
        self._store.save(new)
        self._audit.record(actor_type=ActorType.USER, actor_id=who.email, action=action,
                           entity="trading_state",
                           details={"from": _summary(old), "to": _summary(new), **details})
        return new

    def _refuse(self, who: Principal, action: str, message: str, **details: object) -> Refused:
        self._audit.record(actor_type=ActorType.USER, actor_id=who.email,
                           action="trading.refused", entity="trading_state",
                           details={"attempted": action, "why": message, "alert": True,
                                    **details})
        return Refused(message)

    def get(self, who: Principal) -> TradingState:
        self._guard(who, Permission.VIEW, "view")
        return self._store.get()

    def set_mode(self, who: Principal, mode: TradingMode, reason: str) -> TradingState:
        self._guard(who, Permission.CHANGE_MODE, "set_mode")
        reason = _check_reason(reason)
        if mode is TradingMode.LIVE and not LIVE_TRADING_SUPPORTED:
            raise self._refuse(who, "set_mode", "LIVE trading is disabled in this release",
                               requested=mode.value)
        old = self._store.get()
        new = replace(old, mode=mode, reason=reason, changed_by=who.email,
                      changed_at=self._clock())
        return self._change(who, "trading.mode_changed", new, old)

    def set_autotrade(self, who: Principal, enabled: bool, reason: str) -> TradingState:
        self._guard(who, Permission.CONTROL_AUTOTRADE, "set_autotrade")
        reason = _check_reason(reason)
        old = self._store.get()
        if enabled:
            raise self._refuse(who, "set_autotrade",
                               "automated trading cannot be enabled in this release")
        new = replace(old, autotrade_enabled=False, reason=reason, changed_by=who.email,
                      changed_at=self._clock())
        return self._change(who, "trading.autotrade_changed", new, old)

    def trigger_kill_switch(self, who: Principal, level: KillSwitch,
                            reason: str) -> TradingState:
        self._guard(who, Permission.KILL_SWITCH, "kill_switch")
        reason = _check_reason(reason)
        if level is KillSwitch.OFF:
            raise Refused("use reset to turn the kill switch off")
        old = self._store.get()
        # Escalation only: FLATTEN is never downgraded to HALT by this call.
        target = KillSwitch.FLATTEN if KillSwitch.FLATTEN in (level, old.kill_switch) else level
        new = replace(old, kill_switch=target, autotrade_enabled=False, reason=reason,
                      changed_by=who.email, changed_at=self._clock())
        return self._change(who, "trading.kill_switch_triggered", new, old, alert=True)

    def reset_kill_switch(self, who: Principal, reason: str) -> TradingState:
        self._guard(who, Permission.RESET_KILL_SWITCH, "reset_kill_switch")
        reason = _check_reason(reason)
        old = self._store.get()
        new = replace(old, kill_switch=KillSwitch.OFF, reason=reason, changed_by=who.email,
                      changed_at=self._clock())
        return self._change(who, "trading.kill_switch_reset", new, old, alert=True)


def _summary(s: TradingState) -> dict[str, object]:
    return {"mode": s.mode.value, "autotrade": s.autotrade_enabled,
            "kill_switch": s.kill_switch.value}
