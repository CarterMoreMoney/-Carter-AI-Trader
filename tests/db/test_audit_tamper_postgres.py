"""Audit tamper detection against real PostgreSQL.

Layer 1: the database refuses UPDATE, DELETE and TRUNCATE.
Layer 2: even a superuser who switches the triggers off and edits a row is
caught, because the stored hashes no longer verify.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from carter.audit.log import ActorType, AuditEvent, AuditWriter, InMemoryAuditStore, verify_chain
from carter.db.migrate import MigrationError, Psql
from tests.unit.test_audit import FakeClock

pytestmark = pytest.mark.db


def _store_chain(db: Psql, n: int) -> None:
    store = InMemoryAuditStore()
    writer = AuditWriter(store, clock=FakeClock())
    for i in range(n):
        writer.record(actor_type=ActorType.USER, actor_id="admin@example.com",
                      action="risk.changed", entity="risk_settings", entity_id=str(i),
                      details={"risk": "0.005", "i": i})
    for e in store.events():
        db.query(
            "INSERT INTO audit_log (seq, ts, actor_type, actor_id, action, entity, entity_id, "
            f"details, prev_hash, hash) VALUES ({e.seq}, '{e.ts.isoformat()}', "
            f"'{e.actor_type.value}', '{e.actor_id}', '{e.action}', '{e.entity}', "
            f"'{e.entity_id}', $j${json.dumps(e.details)}$j$::jsonb, '{e.prev_hash}', '{e.hash}')"
        )


def _load(db: Psql) -> list[AuditEvent]:
    rows = db.query(
        "SELECT seq, to_char(ts AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US'), actor_type, "
        "actor_id, action, entity, entity_id, details::text, prev_hash, hash "
        "FROM audit_log ORDER BY seq"
    )
    return [AuditEvent(int(r[0]), datetime.fromisoformat(r[1] + "+00:00"), ActorType(r[2]), r[3],
                       r[4], r[5], r[6], json.loads(r[7]), r[8], r[9]) for r in rows]


def test_database_refuses_changes(db: Psql) -> None:
    _store_chain(db, 5)
    for sql in ("UPDATE audit_log SET actor_id = 'attacker' WHERE seq = 3",
                "DELETE FROM audit_log WHERE seq = 5",
                "TRUNCATE audit_log"):
        with pytest.raises(MigrationError, match="append-only"):
            db.query(sql)
    report = verify_chain(_load(db))
    assert report.ok and report.checked == 5


def test_superuser_edit_with_triggers_disabled_is_detected(db: Psql) -> None:
    _store_chain(db, 5)
    # A superuser can bypass triggers for the session; the hash chain still catches it.
    db.run_script(
        "SET session_replication_role = replica;\n"
        "UPDATE audit_log SET details = '{\"risk\": \"0.05\", \"i\": 2}' WHERE seq = 3;\n"
    )
    report = verify_chain(_load(db))
    assert not report.ok and report.first_bad_seq == 3
    assert report.reason == "content does not match its hash"


def test_superuser_delete_with_triggers_disabled_is_detected(db: Psql) -> None:
    _store_chain(db, 5)
    db.run_script("SET session_replication_role = replica;\nDELETE FROM audit_log WHERE seq = 2;\n")
    report = verify_chain(_load(db))
    assert not report.ok and report.first_bad_seq == 3 and report.reason == "expected seq 2"
