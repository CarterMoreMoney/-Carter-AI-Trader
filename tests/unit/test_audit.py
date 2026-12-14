from __future__ import annotations

import dataclasses
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from carter.audit.log import (
    GENESIS_HASH,
    ActorType,
    AuditError,
    AuditWriter,
    InMemoryAuditStore,
    verify_chain,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def _writer() -> tuple[AuditWriter, InMemoryAuditStore]:
    store = InMemoryAuditStore()
    return AuditWriter(store, clock=FakeClock()), store


def _record(w: AuditWriter, n: int) -> None:
    for i in range(n):
        w.record(
            actor_type=ActorType.USER,
            actor_id="user-1",
            action="settings.changed",
            entity="risk_settings",
            entity_id=str(i),
            details={"old": Decimal("0.005"), "new": Decimal("0.004"), "i": i},
        )


def test_chain_is_valid_and_starts_at_genesis() -> None:
    w, store = _writer()
    _record(w, 5)
    events = store.events()
    assert events[0].prev_hash == GENESIS_HASH
    assert [e.seq for e in events] == [1, 2, 3, 4, 5]
    report = verify_chain(events)
    assert report.ok and report.checked == 5


def test_changed_content_is_detected() -> None:
    w, store = _writer()
    _record(w, 4)
    events = store.events()
    events[2] = dataclasses.replace(events[2], details={"old": "0.005", "new": "0.05", "i": 2})
    report = verify_chain(events)
    assert not report.ok and report.first_bad_seq == 3


def test_removed_event_is_detected() -> None:
    w, store = _writer()
    _record(w, 4)
    events = store.events()
    del events[1]
    report = verify_chain(events)
    assert not report.ok and report.first_bad_seq == 3


def test_reordered_events_are_detected() -> None:
    w, store = _writer()
    _record(w, 3)
    events = store.events()
    events[0], events[1] = events[1], events[0]
    assert not verify_chain(events).ok


def test_rehashed_forgery_is_detected_by_the_next_link() -> None:
    w, store = _writer()
    _record(w, 3)
    events = store.events()
    forged = dataclasses.replace(events[0], actor_id="attacker")
    forged = dataclasses.replace(forged, hash=forged.compute_hash())
    events[0] = forged
    report = verify_chain(events)
    assert not report.ok and report.first_bad_seq == 2


def test_floats_and_naive_times_are_refused() -> None:
    w, _ = _writer()
    with pytest.raises(AuditError, match="floats"):
        w.record(actor_type=ActorType.SYSTEM, actor_id="s", action="x.y", entity="e",
                 details={"price": 1.1})
    naive = AuditWriter(InMemoryAuditStore(), clock=lambda: datetime(2026, 1, 1))
    with pytest.raises(AuditError, match="timezone-aware"):
        naive.record(actor_type=ActorType.SYSTEM, actor_id="s", action="x.y", entity="e")


def test_two_writers_sharing_a_store_keep_one_chain() -> None:
    store = InMemoryAuditStore()
    a, b = AuditWriter(store, clock=FakeClock()), AuditWriter(store, clock=FakeClock())
    threads = [threading.Thread(target=_record, args=(w, 50)) for w in (a, b, a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    events = store.events()
    assert len(events) == 200
    assert verify_chain(events).ok
