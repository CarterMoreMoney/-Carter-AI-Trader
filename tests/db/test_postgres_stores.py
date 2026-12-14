"""End-to-end tests of the PostgreSQL stores through the psycopg driver (runs in CI/Codespaces)."""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.pgdriver

# A plain import on purpose: if psycopg is missing these tests error instead of skipping.
import psycopg  # noqa: E402

from carter.audit.log import AuditWriter, verify_chain  # noqa: E402
from carter.config import TradingMode, load_settings  # noqa: E402
from carter.db.migrate import Psql  # noqa: E402
from carter.db.postgres import (  # noqa: E402
    Database,
    PostgresAuditStore,
    PostgresRefreshTokenStore,
    PostgresTradingStateStore,
    PostgresUserStore,
)
from carter.security.auth import AuthenticationFailed, AuthService  # noqa: E402
from carter.security.crypto import SecretCipher  # noqa: E402
from carter.security.rbac import Role  # noqa: E402
from carter.security.tokens import TokenService  # noqa: E402
from carter.trading_state import KillSwitch, Refused, TradingStateService  # noqa: E402
from tests.support import PASSWORD, ManualClock  # noqa: E402
from carter.security import totp  # noqa: E402


@pytest.fixture
def pg(db: Psql) -> Database:
    return Database(os.environ["CARTER_TEST_DATABASE_URL"])


def test_full_flow_on_postgres(pg: Database) -> None:
    clock = ManualClock()
    settings = load_settings({"CARTER_ENVIRONMENT": "test"})
    audit_store = PostgresAuditStore(pg)
    audit = AuditWriter(audit_store, clock=clock)
    users = PostgresUserStore(pg)
    auth = AuthService(users=users, refresh_tokens=PostgresRefreshTokenStore(pg), audit=audit,
                       tokens=TokenService("p" * 48, 15, clock),
                       cipher=SecretCipher(SecretCipher.generate_key()), settings=settings,
                       clock=clock)
    enrol = auth.create_user("Admin@Example.com", PASSWORD, [Role.ADMIN], "test")
    loaded = users.get_by_email("admin@example.com")
    assert loaded is not None and loaded.roles == {Role.ADMIN}

    code = totp.code_at_step(enrol.totp_secret, totp.current_step(clock.now.timestamp()))
    pair = auth.verify_totp(auth.login_password("admin@example.com", PASSWORD), code)
    who = auth.authenticate(pair.access_token)
    second = auth.refresh(pair.refresh_token)
    with pytest.raises(AuthenticationFailed):
        auth.refresh(pair.refresh_token)  # reuse: whole session revoked
    with pytest.raises(AuthenticationFailed):
        auth.authenticate(second.access_token)

    trading = TradingStateService(PostgresTradingStateStore(pg), audit, clock)
    with pytest.raises(Refused):
        trading.set_mode(who, TradingMode.LIVE, "attempt live")
    assert trading.trigger_kill_switch(who, KillSwitch.HALT, "drill halt").kill_switch \
        is KillSwitch.HALT

    events = audit_store.events()
    assert verify_chain(events).ok
    assert "auth.refresh_reuse_detected" in [e.action for e in events]


def test_database_check_backs_up_the_service(pg: Database) -> None:
    from dataclasses import replace

    store = PostgresTradingStateStore(pg)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.save(replace(store.get(), mode=TradingMode.LIVE))


def test_ledger_on_postgres_reconciles_and_refuses_duplicates(pg: Database) -> None:
    from datetime import timedelta
    from decimal import Decimal as D

    from carter.audit.log import InMemoryAuditStore
    from carter.broker.models import OrderRequest, Side
    from carter.broker.simulated import SimulatedBroker
    from carter.broker.specs import PLACEHOLDER_SPECS
    from carter.db.postgres import PostgresLedgerStore
    from carter.ledger.ledger import VirtualLedger
    from carter.ledger.models import Book, DuplicatePosting

    clock = ManualClock()
    broker = SimulatedBroker(PLACEHOLDER_SPECS, clock=clock)
    broker.set_tick("EURUSD", D("1.10000"), D("1.10010"))
    store = PostgresLedgerStore(pg)
    ledger = VirtualLedger(store, AuditWriter(InMemoryAuditStore(), clock), [7001], clock)
    clock.advance(seconds=1)
    info = ledger.open(capital=D("100"), broker_balance=broker.account_info().balance, by="t")
    clock.advance(seconds=1)
    broker.order_send(OrderRequest("EURUSD", Side.BUY, D("0.01"), D("1.09950"), None, 7001))
    clock.advance(seconds=1)
    broker.set_tick("EURUSD", D("1.09950"), D("1.09960"))
    broker.deposit(D("25"))
    history = broker.history_deals(clock.now - timedelta(days=1), clock.now + timedelta(days=1))
    ledger.post_deals(history)
    assert ledger.balance(Book.CARTER) == D("99.4000")
    assert ledger.reconcile(history, broker.account_info().balance).ok
    with pytest.raises(DuplicatePosting):
        store.append(ledger.entries_for_deal(info, history[-1]))
