"""HTTP API (FastAPI). Thin layer: every rule lives in the services it calls.

This module must NOT use ``from __future__ import annotations``. FastAPI reads
route signatures at runtime; with postponed annotations, a dependency defined
inside ``create_app`` (such as ``principal``) cannot be resolved, and FastAPI
silently treats the parameter as a required query field, so unauthenticated
requests get 422 instead of 401. ``tests/api/test_api.py`` guards against this.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from carter import __version__
from carter.audit.log import AuditEvent, verify_chain
from carter.config import TradingMode
from carter.security.auth import AuthenticationFailed, AuthService, Principal, TokenPair
from carter.security.rbac import Permission, PermissionDenied, permissions_for, require
from carter.trading_state import KillSwitch, Refused, TradingState, TradingStateService


@dataclass(frozen=True)
class Services:
    auth: AuthService
    trading: TradingStateService
    audit_events: Callable[[], Iterable[AuditEvent]]


# -- request and response bodies ------------------------------------------------


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=128)
    device: str | None = Field(default=None, max_length=100)


class MfaOut(BaseModel):
    mfa_token: str


class TotpIn(BaseModel):
    mfa_token: str
    code: str = Field(min_length=6, max_length=6)
    device: str | None = Field(default=None, max_length=100)


class RefreshIn(BaseModel):
    refresh_token: str = Field(max_length=200)
    device: str | None = Field(default=None, max_length=100)


class TokensOut(BaseModel):
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    token_type: str = "bearer"  # noqa: S105 - the OAuth token type name, not a secret


class MeOut(BaseModel):
    user_id: str
    email: str
    roles: list[str]
    permissions: list[str]


class StateOut(BaseModel):
    mode: TradingMode
    autotrade_enabled: bool
    kill_switch: KillSwitch
    reason: str | None
    changed_by: str
    changed_at: datetime | None


class ModeIn(BaseModel):
    mode: TradingMode
    reason: str = Field(max_length=500)


class AutotradeIn(BaseModel):
    enabled: bool
    reason: str = Field(max_length=500)


class KillSwitchIn(BaseModel):
    level: KillSwitch
    reason: str = Field(max_length=500)


class ReasonIn(BaseModel):
    reason: str = Field(max_length=500)


class ChainOut(BaseModel):
    ok: bool
    checked: int
    first_bad_seq: int | None
    reason: str | None


def _tokens(pair: TokenPair) -> TokensOut:
    return TokensOut(
        access_token=pair.access_token,
        access_expires_at=pair.access_expires_at,
        refresh_token=pair.refresh_token,
        refresh_expires_at=pair.refresh_expires_at,
    )


def _state(s: TradingState) -> StateOut:
    return StateOut(mode=s.mode, autotrade_enabled=s.autotrade_enabled,
                    kill_switch=s.kill_switch, reason=s.reason, changed_by=s.changed_by,
                    changed_at=s.changed_at)


_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="not signed in",
    headers={"WWW-Authenticate": "Bearer"},
)


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="Carter AI Trader API", version=__version__)
    bearer = HTTPBearer(auto_error=False)

    def principal(
        creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Principal:
        if creds is None:
            raise _UNAUTHORIZED
        try:
            return services.auth.authenticate(creds.credentials)
        except AuthenticationFailed:
            raise _UNAUTHORIZED from None

    def client_ip(request: Request) -> str | None:
        return request.client.host if request.client else None

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/v1/auth/login")
    def login(body: LoginIn, request: Request) -> MfaOut:
        try:
            token = services.auth.login_password(
                body.email, body.password, device=body.device, ip=client_ip(request)
            )
        except AuthenticationFailed:
            raise _UNAUTHORIZED from None
        return MfaOut(mfa_token=token)

    @app.post("/api/v1/auth/totp")
    def verify_code(body: TotpIn, request: Request) -> TokensOut:
        try:
            pair = services.auth.verify_totp(
                body.mfa_token, body.code, device=body.device, ip=client_ip(request)
            )
        except AuthenticationFailed:
            raise _UNAUTHORIZED from None
        return _tokens(pair)

    @app.post("/api/v1/auth/refresh")
    def refresh(body: RefreshIn) -> TokensOut:
        try:
            return _tokens(services.auth.refresh(body.refresh_token, device=body.device))
        except AuthenticationFailed:
            raise _UNAUTHORIZED from None

    @app.post("/api/v1/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
    def logout(body: RefreshIn) -> None:
        services.auth.logout(body.refresh_token)

    @app.get("/api/v1/me")
    def me(who: Annotated[Principal, Depends(principal)]) -> MeOut:
        return MeOut(
            user_id=str(who.user_id),
            email=who.email,
            roles=sorted(r.value for r in who.roles),
            permissions=sorted(p.value for p in permissions_for(who.roles)),
        )

    def _run(call: Callable[[], TradingState]) -> StateOut:
        try:
            return _state(call())
        except PermissionDenied as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
        except Refused as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    @app.get("/api/v1/trading/state")
    def get_state(who: Annotated[Principal, Depends(principal)]) -> StateOut:
        return _run(lambda: services.trading.get(who))

    @app.put("/api/v1/trading/mode")
    def set_mode(body: ModeIn, who: Annotated[Principal, Depends(principal)]) -> StateOut:
        return _run(lambda: services.trading.set_mode(who, body.mode, body.reason))

    @app.post("/api/v1/trading/autotrade")
    def set_autotrade(body: AutotradeIn, who: Annotated[Principal, Depends(principal)]) -> StateOut:
        return _run(lambda: services.trading.set_autotrade(who, body.enabled, body.reason))

    @app.post("/api/v1/trading/kill-switch")
    def kill_switch(body: KillSwitchIn, who: Annotated[Principal, Depends(principal)]) -> StateOut:
        return _run(lambda: services.trading.trigger_kill_switch(who, body.level, body.reason))

    @app.post("/api/v1/trading/kill-switch/reset")
    def reset_kill_switch(body: ReasonIn, who: Annotated[Principal, Depends(principal)]) -> StateOut:
        return _run(lambda: services.trading.reset_kill_switch(who, body.reason))

    @app.get("/api/v1/audit/verify")
    def verify_audit(who: Annotated[Principal, Depends(principal)]) -> ChainOut:
        try:
            require(who.roles, Permission.VIEW_AUDIT)
        except PermissionDenied as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
        r = verify_chain(list(services.audit_events()))
        return ChainOut(ok=r.ok, checked=r.checked, first_bad_seq=r.first_bad_seq,
                        reason=r.reason)

    return app
