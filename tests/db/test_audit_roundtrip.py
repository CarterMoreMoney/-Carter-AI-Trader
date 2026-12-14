"""The canonical hash must survive storage in PostgreSQL unchanged."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

import pytest

from carter.audit.log import ActorType, AuditEvent, AuditWriter, InMemoryAuditStore, verify_chain
from carter.db.migrate import Psql
from tests.unit.test_audit import FakeClock

pytestmark = pytest.mark.db


def _sql_text(value: str | None) -> str:
    return "NULL" if value is None else "$q$" + value + "$q$"


def test_events_round_trip_through_postgres(db: Psql) -> None:
    store = InMemoryAuditStore()
    writer = AuditWriter(store, clock=FakeClock())
    writer.record(actor_type=ActorType.SYSTEM, actor_id="bootstrap", action="system.started",
                  entity="system")
    writer.record(actor_type=ActorType.USER, actor_id="u-1", action="risk.changed",
                  entity="risk_settings", entity_id="7",
                  details={"from": Decimal("0.005"), "to": Decimal("0.004"),
                           "note": "Unicode ✓ and \"quotes\"", "nested": {"b": [1, 2], "a": None}})
    for e in store.events():
        db.query(
            "INSERT INTO audit_log (seq, ts, actor_type, actor_id, action, entity, entity_id, "
            "details, prev_hash, hash) VALUES "
            f"({e.seq}, '{e.ts.isoformat()}', '{e.actor_type.value}', {_sql_text(e.actor_id)}, "
            f"'{e.action}', '{e.entity}', {_sql_text(e.entity_id)}, "
            f"{_sql_text(json.dumps(e.details))}::jsonb, '{e.prev_hash}', '{e.hash}')"
        )
    rows = db.query(
        "SELECT seq, to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US'), actor_type, "
        "actor_id, action, entity, coalesce(entity_id, '<null>'), details::text, prev_hash, hash "
        "FROM audit_log ORDER BY seq"
    )
    loaded = [
        AuditEvent(
            seq=int(r[0]),
            ts=datetime.fromisoformat(r[1] + "+00:00"),
            actor_type=ActorType(r[2]),
            actor_id=r[3],
            action=r[4],
            entity=r[5],
            entity_id=None if r[6] == "<null>" else r[6],
            details=json.loads(r[7]),
            prev_hash=r[8],
            hash=r[9],
        )
        for r in rows
    ]
    assert len(loaded) == 2
    assert verify_chain(loaded).ok
