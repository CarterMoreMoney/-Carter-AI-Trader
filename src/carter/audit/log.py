"""Hash-chained, append-only audit log.

Each event's SHA-256 hash covers its canonical content plus the previous
event's hash. Changing, removing or re-ordering any event breaks every hash
after it, which ``verify_chain`` reports. The database adds a second layer:
it refuses updates and deletes and checks that each new row links to the last.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

GENESIS_HASH = "0" * 64

JsonValue = str | int | bool | None | list["JsonValue"] | dict[str, "JsonValue"]


class ActorType(StrEnum):
    USER = "user"
    ENGINE = "engine"
    SYSTEM = "system"


class AuditError(RuntimeError):
    pass


class AuditConflict(AuditError):
    """Another writer appended first; re-read the chain head and retry."""


def normalise_details(value: Any) -> JsonValue:
    """Convert details to JSON values that survive a database round trip unchanged.

    Floats are refused because their text form can change; money and prices
    must be passed as Decimal (stored as strings) or integers.
    """
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        raise AuditError("floats are not allowed in audit details; use Decimal or str")
    if isinstance(value, datetime):
        return format_ts(value)
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): normalise_details(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [normalise_details(v) for v in value]
    raise AuditError(f"unsupported audit detail type: {type(value).__name__}")


def format_ts(ts: datetime) -> str:
    if ts.tzinfo is None:
        raise AuditError("audit timestamps must be timezone-aware")
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class AuditEvent:
    seq: int
    ts: datetime
    actor_type: ActorType
    actor_id: str
    action: str
    entity: str
    entity_id: str | None
    details: dict[str, JsonValue] = field(default_factory=dict)
    prev_hash: str = GENESIS_HASH
    hash: str = ""

    def canonical(self) -> bytes:
        body = {
            "seq": self.seq,
            "ts": format_ts(self.ts),
            "actor_type": self.actor_type.value,
            "actor_id": self.actor_id,
            "action": self.action,
            "entity": self.entity,
            "entity_id": self.entity_id,
            "details": self.details,
            "prev_hash": self.prev_hash,
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()

    def compute_hash(self) -> str:
        return hashlib.sha256(self.canonical()).hexdigest()


class AuditStore(Protocol):
    def head(self) -> tuple[int, str] | None:
        """Return (seq, hash) of the last event, or None if empty."""

    def append(self, event: AuditEvent) -> None:
        """Store the event; raise AuditConflict if it does not link to the head."""

    def events(self) -> Iterable[AuditEvent]:
        """All events in sequence order."""


class InMemoryAuditStore:
    """Reference store with the same linkage rules as the database."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def head(self) -> tuple[int, str] | None:
        with self._lock:
            if not self._events:
                return None
            last = self._events[-1]
            return last.seq, last.hash

    def append(self, event: AuditEvent) -> None:
        with self._lock:
            expected_seq = self._events[-1].seq + 1 if self._events else 1
            expected_prev = self._events[-1].hash if self._events else GENESIS_HASH
            if event.seq != expected_seq or event.prev_hash != expected_prev:
                raise AuditConflict(f"event {event.seq} does not link to the chain head")
            self._events.append(event)

    def events(self) -> list[AuditEvent]:
        with self._lock:
            return list(self._events)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AuditWriter:
    def __init__(
        self,
        store: AuditStore,
        clock: Callable[[], datetime] = _utcnow,
        max_retries: int = 5,
    ) -> None:
        self._store = store
        self._clock = clock
        self._max_retries = max_retries
        self._lock = threading.Lock()

    def record(
        self,
        *,
        actor_type: ActorType,
        actor_id: str,
        action: str,
        entity: str,
        entity_id: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        normalised = normalise_details(dict(details or {}))
        assert isinstance(normalised, dict)
        with self._lock:
            for _ in range(self._max_retries):
                head = self._store.head()
                seq, prev = (head[0] + 1, head[1]) if head else (1, GENESIS_HASH)
                draft = AuditEvent(
                    seq=seq,
                    ts=self._clock(),
                    actor_type=actor_type,
                    actor_id=actor_id,
                    action=action,
                    entity=entity,
                    entity_id=entity_id,
                    details=normalised,
                    prev_hash=prev,
                )
                event = AuditEvent(**{**draft.__dict__, "hash": draft.compute_hash()})
                try:
                    self._store.append(event)
                except AuditConflict:
                    continue
                return event
        raise AuditError("could not append to the audit log after repeated conflicts")


@dataclass(frozen=True)
class ChainReport:
    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str | None = None


def verify_chain(events: Sequence[AuditEvent] | Iterable[AuditEvent]) -> ChainReport:
    prev = GENESIS_HASH
    expected_seq = 1
    checked = 0
    for event in events:
        if event.seq != expected_seq:
            return ChainReport(False, checked, event.seq, f"expected seq {expected_seq}")
        if event.prev_hash != prev:
            return ChainReport(False, checked, event.seq, "does not link to previous event")
        if event.compute_hash() != event.hash:
            return ChainReport(False, checked, event.seq, "content does not match its hash")
        prev = event.hash
        expected_seq += 1
        checked += 1
    return ChainReport(True, checked)
