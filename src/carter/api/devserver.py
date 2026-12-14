"""Development server: the API backed by in-memory stores (SIMULATION only).

Run in Codespaces with ``python -m carter.api.devserver``. It creates one admin
user with a random password and prints the password and the two-factor secret
so you can add it to an authenticator app. Nothing is saved; every restart
starts fresh. Never use this for anything but development.
"""

from __future__ import annotations

import os
import secrets
from datetime import UTC, datetime

from carter.api.app import Services, create_app
from carter.audit.log import AuditWriter, InMemoryAuditStore
from carter.config import Environment, load_settings
from carter.security.auth import AuthService
from carter.security.crypto import SecretCipher
from carter.security.rbac import Role
from carter.security.store import InMemoryRefreshTokenStore, InMemoryUserStore
from carter.security.tokens import TokenService
from carter.trading_state import InMemoryTradingStateStore, TradingStateService


def build() -> tuple[Services, str, str, str]:
    settings = load_settings()
    if settings.environment is Environment.PRODUCTION:
        raise SystemExit("the development server refuses to run in production")
    audit_store = InMemoryAuditStore()
    audit = AuditWriter(audit_store)
    auth = AuthService(
        users=InMemoryUserStore(),
        refresh_tokens=InMemoryRefreshTokenStore(),
        audit=audit,
        tokens=TokenService(secrets.token_urlsafe(48), settings.access_token_minutes,
                            clock=_now),
        cipher=SecretCipher(SecretCipher.generate_key()),
        settings=settings,
    )
    email = os.environ.get("CARTER_DEV_ADMIN_EMAIL", "admin@carter.local")
    password = secrets.token_urlsafe(18)
    enrolment = auth.create_user(email, password, [Role.ADMIN], created_by="devserver")
    trading = TradingStateService(InMemoryTradingStateStore(), audit)
    services = Services(auth=auth, trading=trading, audit_events=audit_store.events)
    return services, email, password, enrolment.provisioning_uri


def _now() -> datetime:
    return datetime.now(UTC)


def main() -> None:
    import uvicorn

    services, email, password, uri = build()
    secret = uri.split("secret=")[1].split("&")[0]
    print("\nCarter development server (SIMULATION, in-memory, nothing is saved)")
    print(f"  admin email:    {email}")
    print(f"  admin password: {password}")
    print(f"  2FA secret:     {secret}  (add it to an authenticator app)")
    print("  API docs:       open the forwarded port 8000 and add /docs\n")
    uvicorn.run(create_app(services), host="0.0.0.0", port=8000)  # noqa: S104 - dev container


if __name__ == "__main__":
    main()
