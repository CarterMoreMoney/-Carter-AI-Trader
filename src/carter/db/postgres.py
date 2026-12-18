"""PostgreSQL implementations of the storage interfaces (psycopg 3).

Each method runs in its own short transaction. The SQL is kept in module
constants so it can be reviewed in one place and checked against the real
schema by the test suite.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from carter.audit.log import ActorType, AuditConflict, AuditEvent
from carter.config import TradingMode
from carter.ledger.models import (
    Book,
    DuplicatePosting,
    EntryType,
    LedgerEntry,
    LedgerError,
    LedgerInfo,
)
from carter.security.rbac import Role
from carter.gateway.models import SymbolInfo
from carter.gateway.wire import to_json
from carter.security.store import DuplicateUser, RefreshToken, User
from carter.symbols.registry import SymbolRecord, SymbolStatus
from carter.sync.account import AccountSnapshot
from carter.symbols.verify import spec_hash
from carter.trading_state import KillSwitch, TradingState

# -- SQL ---------------------------------------------------------------------------

USER_COLUMNS = """
    u.id, u.email, u.password_hash, u.totp_secret_enc, u.totp_last_step, u.is_active,
    u.failed_logins, u.failed_totp, u.locked_until,
    coalesce(array_agg(r.name ORDER BY r.name) FILTER (WHERE r.name IS NOT NULL), '{}')
"""
USER_FROM = """
    FROM users u
    LEFT JOIN user_roles ur ON ur.user_id = u.id
    LEFT JOIN roles r ON r.id = ur.role_id
"""
SELECT_USER_BY_ID = f"SELECT {USER_COLUMNS} {USER_FROM} WHERE u.id = %s GROUP BY u.id"
SELECT_USER_BY_EMAIL = f"SELECT {USER_COLUMNS} {USER_FROM} WHERE u.email = %s GROUP BY u.id"
INSERT_USER = """
    INSERT INTO users (id, email, password_hash, totp_secret_enc, totp_last_step, is_active,
                       failed_logins, failed_totp, locked_until)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
UPDATE_USER = """
    UPDATE users SET email = %s, password_hash = %s, totp_secret_enc = %s, totp_last_step = %s,
        is_active = %s, failed_logins = %s, failed_totp = %s, locked_until = %s,
        updated_at = now()
    WHERE id = %s
"""
DELETE_USER_ROLES = "DELETE FROM user_roles WHERE user_id = %s"
INSERT_USER_ROLE = "INSERT INTO user_roles (user_id, role_id) SELECT %s, id FROM roles WHERE name = %s"

REFRESH_COLUMNS = (
    "id, user_id, family_id, token_hash, device, created_at, expires_at, revoked_at, replaced_by"
)
INSERT_REFRESH = f"INSERT INTO refresh_tokens ({REFRESH_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
SELECT_REFRESH_BY_HASH = f"SELECT {REFRESH_COLUMNS} FROM refresh_tokens WHERE token_hash = %s"
REVOKE_FOR_ROTATION = """
    UPDATE refresh_tokens SET revoked_at = %s, replaced_by = %s
    WHERE id = %s AND revoked_at IS NULL
"""
REVOKE_FAMILY = (
    "UPDATE refresh_tokens SET revoked_at = %s WHERE family_id = %s AND revoked_at IS NULL"
)
FAMILY_ACTIVE = """
    SELECT EXISTS (SELECT 1 FROM refresh_tokens
                   WHERE family_id = %s AND revoked_at IS NULL AND expires_at > %s)
"""
DEVICES_FOR = (
    "SELECT DISTINCT device FROM refresh_tokens WHERE user_id = %s AND device IS NOT NULL"
)

AUDIT_HEAD = "SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1"
AUDIT_INSERT = """
    INSERT INTO audit_log (seq, ts, actor_type, actor_id, action, entity, entity_id, details,
                           prev_hash, hash)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
AUDIT_SELECT = """
    SELECT seq, ts, actor_type, actor_id, action, entity, entity_id, details, prev_hash, hash
    FROM audit_log ORDER BY seq
"""

TRADING_SELECT = """
    SELECT mode, autotrade_enabled, kill_switch, reason, changed_by, changed_at
    FROM trading_state WHERE id = 1
"""
TRADING_UPDATE = """
    UPDATE trading_state SET mode = %s, autotrade_enabled = %s, kill_switch = %s, reason = %s,
        changed_by = %s, changed_at = coalesce(%s, now())
    WHERE id = 1
"""

LEDGER_OPEN = """
    INSERT INTO ledgers (name, opening_capital, currency, opened_at) VALUES (%s, %s, %s, %s)
    RETURNING id, name, opening_capital, currency, opened_at, status
"""
LEDGER_CURRENT = """
    SELECT id, name, opening_capital, currency, opened_at, status FROM ledgers
    WHERE status = 'OPEN'
"""
LEDGER_ENTRY_COLUMNS = (
    "ledger_id, book, entry_type, amount, currency, occurred_at, created_by, mt5_deal_ticket, "
    "position_id, magic, reason, reverses_entry_id"
)
LEDGER_INSERT = f"""
    INSERT INTO ledger_entries ({LEDGER_ENTRY_COLUMNS})
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
"""
LEDGER_ENTRIES = f"""
    SELECT {LEDGER_ENTRY_COLUMNS}, id FROM ledger_entries WHERE ledger_id = %s ORDER BY id
"""

SYMBOL_UPSERT = """
    INSERT INTO symbols (canonical, broker_name, status, spec_hash, decided_by, decided_at, reason)
    VALUES (%s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (canonical) DO UPDATE SET broker_name = EXCLUDED.broker_name,
        status = EXCLUDED.status, spec_hash = EXCLUDED.spec_hash,
        decided_by = EXCLUDED.decided_by, decided_at = EXCLUDED.decided_at,
        reason = EXCLUDED.reason
"""
SYMBOL_COLUMNS = "canonical, broker_name, status, spec_hash, decided_by, decided_at, reason"
SYMBOL_GET = f"SELECT {SYMBOL_COLUMNS} FROM symbols WHERE canonical = %s"
SYMBOL_ALL = f"SELECT {SYMBOL_COLUMNS} FROM symbols ORDER BY canonical"
SPEC_RECORD = """
    INSERT INTO symbol_specs (broker_name, spec_hash, spec) VALUES (%s, %s, %s)
    ON CONFLICT (broker_name, spec_hash) DO NOTHING
"""

SNAPSHOT_COLUMNS = (
    "ts, login, server, balance, credit, equity, margin, free_margin, margin_level, "
    "open_positions, ledger_balance, ledger_equity"
)
SNAPSHOT_INSERT = f"""
    INSERT INTO account_snapshots ({SNAPSHOT_COLUMNS})
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
SNAPSHOT_LATEST = f"SELECT {SNAPSHOT_COLUMNS} FROM account_snapshots ORDER BY ts DESC, id DESC LIMIT 1"


class _RotationLost(Exception):
    pass


class Database:
    def __init__(self, url: str) -> None:
        self._url = url

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Cursor[Any]]:
        with psycopg.connect(self._url) as conn, conn.transaction(), conn.cursor() as cur:
            yield cur


# -- users -------------------------------------------------------------------------


def _user(row: tuple[Any, ...]) -> User:
    return User(
        id=row[0], email=row[1], password_hash=row[2],
        totp_secret_enc=bytes(row[3]) if row[3] is not None else None,
        totp_last_step=row[4], is_active=row[5], failed_logins=row[6], failed_totp=row[7],
        locked_until=row[8], roles=frozenset(Role(r) for r in row[9]),
    )


class PostgresUserStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, user: User) -> None:
        try:
            with self._db.transaction() as cur:
                cur.execute(INSERT_USER, (
                    user.id, user.email, user.password_hash, user.totp_secret_enc,
                    user.totp_last_step, user.is_active, user.failed_logins, user.failed_totp,
                    user.locked_until,
                ))
                for role in sorted(user.roles):
                    cur.execute(INSERT_USER_ROLE, (user.id, role.value))
        except psycopg.errors.UniqueViolation as exc:
            raise DuplicateUser(user.email) from exc

    def get(self, user_id: uuid.UUID) -> User | None:
        with self._db.transaction() as cur:
            cur.execute(SELECT_USER_BY_ID, (user_id,))
            row = cur.fetchone()
        return _user(row) if row else None

    def get_by_email(self, email: str) -> User | None:
        with self._db.transaction() as cur:
            cur.execute(SELECT_USER_BY_EMAIL, (email,))
            row = cur.fetchone()
        return _user(row) if row else None

    def save(self, user: User) -> None:
        with self._db.transaction() as cur:
            cur.execute(UPDATE_USER, (
                user.email, user.password_hash, user.totp_secret_enc, user.totp_last_step,
                user.is_active, user.failed_logins, user.failed_totp, user.locked_until, user.id,
            ))
            if cur.rowcount != 1:
                raise KeyError(user.id)
            cur.execute(DELETE_USER_ROLES, (user.id,))
            for role in sorted(user.roles):
                cur.execute(INSERT_USER_ROLE, (user.id, role.value))


# -- refresh tokens -------------------------------------------------------------------


def _token(row: tuple[Any, ...]) -> RefreshToken:
    return RefreshToken(
        id=row[0], user_id=row[1], family_id=row[2], token_hash=bytes(row[3]), device=row[4],
        created_at=row[5], expires_at=row[6], revoked_at=row[7], replaced_by=row[8],
    )


def _token_params(t: RefreshToken) -> tuple[Any, ...]:
    return (t.id, t.user_id, t.family_id, t.token_hash, t.device, t.created_at, t.expires_at,
            t.revoked_at, t.replaced_by)


class PostgresRefreshTokenStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, token: RefreshToken) -> None:
        with self._db.transaction() as cur:
            cur.execute(INSERT_REFRESH, _token_params(token))

    def get_by_hash(self, token_hash: bytes) -> RefreshToken | None:
        with self._db.transaction() as cur:
            cur.execute(SELECT_REFRESH_BY_HASH, (token_hash,))
            row = cur.fetchone()
        return _token(row) if row else None

    def rotate(self, old: RefreshToken, new: RefreshToken, at: datetime) -> bool:
        try:
            with self._db.transaction() as cur:
                cur.execute(INSERT_REFRESH, _token_params(new))
                cur.execute(REVOKE_FOR_ROTATION, (at, new.id, old.id))
                if cur.rowcount != 1:
                    # Someone else rotated it first: abort, which undoes the insert.
                    raise _RotationLost
        except _RotationLost:
            return False
        return True

    def revoke_family(self, family_id: uuid.UUID, at: datetime) -> int:
        with self._db.transaction() as cur:
            cur.execute(REVOKE_FAMILY, (at, family_id))
            return cur.rowcount

    def family_active(self, family_id: uuid.UUID, at: datetime) -> bool:
        with self._db.transaction() as cur:
            cur.execute(FAMILY_ACTIVE, (family_id, at))
            row = cur.fetchone()
        return bool(row and row[0])

    def devices_for(self, user_id: uuid.UUID) -> set[str]:
        with self._db.transaction() as cur:
            cur.execute(DEVICES_FOR, (user_id,))
            return {r[0] for r in cur.fetchall()}


# -- audit -------------------------------------------------------------------------------


class PostgresAuditStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def head(self) -> tuple[int, str] | None:
        with self._db.transaction() as cur:
            cur.execute(AUDIT_HEAD)
            row = cur.fetchone()
        return (int(row[0]), str(row[1])) if row else None

    def append(self, event: AuditEvent) -> None:
        try:
            with self._db.transaction() as cur:
                cur.execute(AUDIT_INSERT, (
                    event.seq, event.ts, event.actor_type.value, event.actor_id, event.action,
                    event.entity, event.entity_id, Jsonb(event.details), event.prev_hash,
                    event.hash,
                ))
        except (psycopg.errors.UniqueViolation, psycopg.errors.RaiseException) as exc:
            if isinstance(exc, psycopg.errors.RaiseException) and "link" not in str(exc):
                raise
            raise AuditConflict(str(exc)) from exc

    def events(self) -> list[AuditEvent]:
        with self._db.transaction() as cur:
            cur.execute(AUDIT_SELECT)
            rows = cur.fetchall()
        return [
            AuditEvent(seq=r[0], ts=r[1], actor_type=ActorType(r[2]), actor_id=r[3],
                       action=r[4], entity=r[5], entity_id=r[6], details=r[7],
                       prev_hash=r[8], hash=r[9])
            for r in rows
        ]


# -- trading state -------------------------------------------------------------------------


class PostgresTradingStateStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self) -> TradingState:
        with self._db.transaction() as cur:
            cur.execute(TRADING_SELECT)
            row = cur.fetchone()
        if row is None:
            raise RuntimeError("trading_state row is missing; run migrations")
        return TradingState(mode=TradingMode(row[0]), autotrade_enabled=row[1],
                            kill_switch=KillSwitch(row[2]), reason=row[3], changed_by=row[4],
                            changed_at=row[5])

    def save(self, state: TradingState) -> None:
        with self._db.transaction() as cur:
            cur.execute(TRADING_UPDATE, (state.mode.value, state.autotrade_enabled,
                                         state.kill_switch.value, state.reason,
                                         state.changed_by, state.changed_at))


# -- ledger --------------------------------------------------------------------------------


def _ledger_info(row: tuple[Any, ...]) -> LedgerInfo:
    return LedgerInfo(id=row[0], name=row[1], opening_capital=row[2], currency=row[3].strip(),
                      opened_at=row[4], status=row[5])


class PostgresLedgerStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def open_ledger(self, name: str, capital: Decimal, currency: str,
                    at: datetime) -> LedgerInfo:
        try:
            with self._db.transaction() as cur:
                cur.execute(LEDGER_OPEN, (name, capital, currency, at))
                row = cur.fetchone()
        except psycopg.errors.UniqueViolation as exc:
            raise LedgerError("a ledger is already open") from exc
        assert row is not None
        return _ledger_info(row)

    def current(self) -> LedgerInfo | None:
        with self._db.transaction() as cur:
            cur.execute(LEDGER_CURRENT)
            row = cur.fetchone()
        return _ledger_info(row) if row else None

    def append(self, entries: Sequence[LedgerEntry]) -> list[LedgerEntry]:
        stored: list[LedgerEntry] = []
        try:
            with self._db.transaction() as cur:
                for e in entries:
                    cur.execute(LEDGER_INSERT, (
                        e.ledger_id, e.book.value, e.entry_type.value, e.amount, e.currency,
                        e.occurred_at, e.created_by, e.mt5_deal_ticket, e.position_id, e.magic,
                        e.reason, e.reverses_entry_id,
                    ))
                    row = cur.fetchone()
                    assert row is not None
                    stored.append(replace(e, id=int(row[0])))
        except psycopg.errors.UniqueViolation as exc:
            if "ledger_entries_deal_once" in str(exc):
                raise DuplicatePosting(str(exc)) from exc
            raise LedgerError(str(exc)) from exc
        except (psycopg.errors.RaiseException, psycopg.errors.CheckViolation) as exc:
            raise LedgerError(str(exc)) from exc
        return stored

    def entries(self, ledger_id: uuid.UUID) -> list[LedgerEntry]:
        with self._db.transaction() as cur:
            cur.execute(LEDGER_ENTRIES, (ledger_id,))
            rows = cur.fetchall()
        return [
            LedgerEntry(ledger_id=r[0], book=Book(r[1]), entry_type=EntryType(r[2]), amount=r[3],
                        currency=r[4].strip(), occurred_at=r[5], created_by=r[6],
                        mt5_deal_ticket=r[7], position_id=r[8], magic=r[9], reason=r[10],
                        reverses_entry_id=r[11], id=r[12])
            for r in rows
        ]


# -- symbols -------------------------------------------------------------------------------


def _symbol_record(row: tuple[Any, ...]) -> SymbolRecord:
    return SymbolRecord(canonical=row[0], broker_name=row[1], status=SymbolStatus(row[2]),
                        spec_hash=row[3].strip(), decided_by=row[4], decided_at=row[5],
                        reason=row[6])


class PostgresSymbolStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, canonical: str) -> SymbolRecord | None:
        with self._db.transaction() as cur:
            cur.execute(SYMBOL_GET, (canonical,))
            row = cur.fetchone()
        return _symbol_record(row) if row else None

    def save(self, record: SymbolRecord) -> None:
        with self._db.transaction() as cur:
            cur.execute(SYMBOL_UPSERT, (record.canonical, record.broker_name,
                                        record.status.value, record.spec_hash,
                                        record.decided_by, record.decided_at, record.reason))

    def all(self) -> list[SymbolRecord]:
        with self._db.transaction() as cur:
            cur.execute(SYMBOL_ALL)
            rows = cur.fetchall()
        return [_symbol_record(r) for r in rows]

    def record_spec(self, info: SymbolInfo) -> None:
        with self._db.transaction() as cur:
            cur.execute(SPEC_RECORD, (info.name, spec_hash(info), Jsonb(to_json(info))))


# -- account snapshots -----------------------------------------------------------------------


class PostgresSnapshotStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, s: AccountSnapshot) -> None:
        with self._db.transaction() as cur:
            cur.execute(SNAPSHOT_INSERT, (s.ts, s.login, s.server, s.balance, s.credit, s.equity,
                                          s.margin, s.free_margin, s.margin_level,
                                          s.open_positions, s.ledger_balance, s.ledger_equity))

    def latest(self) -> AccountSnapshot | None:
        with self._db.transaction() as cur:
            cur.execute(SNAPSHOT_LATEST)
            row = cur.fetchone()
        return AccountSnapshot(*row) if row else None
