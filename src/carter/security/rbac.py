"""Roles and permissions. Every protected action names one permission."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    TRADER = "trader"
    ADMIN = "admin"


class Permission(StrEnum):
    VIEW = "view"
    CONTROL_AUTOTRADE = "control_autotrade"
    CLOSE_POSITIONS = "close_positions"
    KILL_SWITCH = "kill_switch"
    RESET_KILL_SWITCH = "reset_kill_switch"
    CHANGE_MODE = "change_mode"
    CHANGE_RISK = "change_risk"
    MANAGE_USERS = "manage_users"
    LEDGER_ADJUST = "ledger_adjust"
    VIEW_AUDIT = "view_audit"
    APPROVE_SYMBOLS = "approve_symbols"


_VIEWER = frozenset({Permission.VIEW})
_TRADER = _VIEWER | {
    Permission.CONTROL_AUTOTRADE,
    Permission.CLOSE_POSITIONS,
    Permission.KILL_SWITCH,
}
_ADMIN = frozenset(Permission)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: _VIEWER,
    Role.TRADER: frozenset(_TRADER),
    Role.ADMIN: _ADMIN,
}


class PermissionDenied(PermissionError):
    def __init__(self, permission: Permission) -> None:
        super().__init__(f"permission required: {permission.value}")
        self.permission = permission


def permissions_for(roles: Iterable[Role]) -> frozenset[Permission]:
    granted: set[Permission] = set()
    for role in roles:
        granted |= ROLE_PERMISSIONS[role]
    return frozenset(granted)


def require(roles: Iterable[Role], permission: Permission) -> None:
    if permission not in permissions_for(roles):
        raise PermissionDenied(permission)
