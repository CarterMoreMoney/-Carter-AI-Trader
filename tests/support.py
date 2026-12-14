"""Shared builders for tests: services wired to in-memory stores and a fake clock."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from carter.audit.log import AuditWriter, InMemoryAuditStore
from carter.config import Settings, load_settings
from carter.security import totp
from carter.security.auth import AuthService, Enrolment, TokenPair
from carter.security.crypto import SecretCipher
from carter.security.rbac import Role
from carter.security.store import InMemoryRefreshTokenStore, InMemoryUserStore
from carter.security.tokens import TokenService
from carter.trading_state import InMemoryTradingStateStore, TradingStateService

PASSWORD = "correct horse battery staple"


@dataclass
class ManualClock:
    now: datetime = field(default_factory=lambda: datetime(2026, 12, 14, 12, tzinfo=UTC))

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@dataclass
class World:
    clock: ManualClock
    settings: Settings
    audit_store: InMemoryAuditStore
    users: InMemoryUserStore
    refresh: InMemoryRefreshTokenStore
    auth: AuthService
    trading: TradingStateService

    def enrol(self, email: str, *roles: Role) -> Enrolment:
        return self.auth.create_user(email, PASSWORD, roles, created_by="test-setup")

    def code(self, enrolment: Enrolment) -> str:
        return totp.code_at_step(enrolment.totp_secret, totp.current_step(self.clock.now.timestamp()))

    def sign_in(self, enrolment: Enrolment, device: str = "ipad") -> TokenPair:
        mfa = self.auth.login_password(enrolment.user.email, PASSWORD, device=device)
        pair = self.auth.verify_totp(mfa, self.code(enrolment), device=device)
        self.clock.advance(seconds=31)  # next sign-in needs a fresh TOTP step
        return pair

    def actions(self) -> list[str]:
        return [e.action for e in self.audit_store.events()]


def build_world() -> World:
    clock = ManualClock()
    settings = load_settings({"CARTER_ENVIRONMENT": "test"})
    audit_store = InMemoryAuditStore()
    audit = AuditWriter(audit_store, clock=clock)
    users = InMemoryUserStore()
    refresh = InMemoryRefreshTokenStore()
    auth = AuthService(
        users=users,
        refresh_tokens=refresh,
        audit=audit,
        tokens=TokenService("t" * 48, settings.access_token_minutes, clock),
        cipher=SecretCipher(SecretCipher.generate_key()),
        settings=settings,
        clock=clock,
    )
    trading = TradingStateService(InMemoryTradingStateStore(), audit, clock)
    return World(clock, settings, audit_store, users, refresh, auth, trading)
