"""Approved symbols: who approved which contract, and when it changed.

An approval names the exact contract fingerprint (spec hash) that was reviewed.
On every start the engine re-checks: if the broker's contract has changed, the
symbol is paused until someone reviews and approves the new version.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from carter.audit.log import ActorType, AuditWriter
from carter.gateway.models import SymbolInfo
from carter.security.auth import Principal
from carter.security.rbac import Permission, require
from carter.symbols.verify import SymbolReport, Verdict, spec_differences, spec_hash


class SymbolStatus(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PAUSED = "PAUSED"  # contract changed since approval


@dataclass(frozen=True)
class SymbolRecord:
    canonical: str
    broker_name: str
    status: SymbolStatus
    spec_hash: str
    decided_by: str
    decided_at: datetime
    reason: str


class SymbolStore(Protocol):
    def get(self, canonical: str) -> SymbolRecord | None: ...
    def save(self, record: SymbolRecord) -> None: ...
    def all(self) -> list[SymbolRecord]: ...


class InMemorySymbolStore:
    def __init__(self) -> None:
        self._records: dict[str, SymbolRecord] = {}
        self._lock = threading.Lock()

    def get(self, canonical: str) -> SymbolRecord | None:
        with self._lock:
            return self._records.get(canonical)

    def save(self, record: SymbolRecord) -> None:
        with self._lock:
            self._records[record.canonical] = record

    def all(self) -> list[SymbolRecord]:
        with self._lock:
            return sorted(self._records.values(), key=lambda r: r.canonical)


class ApprovalRefused(Exception):
    pass


def _utcnow() -> datetime:
    return datetime.now(UTC)


class SymbolRegistry:
    def __init__(self, store: SymbolStore, audit: AuditWriter,
                 clock: Callable[[], datetime] = _utcnow) -> None:
        self._store = store
        self._audit = audit
        self._clock = clock

    def _log(self, who: str, action: str, canonical: str, **details: object) -> None:
        self._audit.record(actor_type=ActorType.USER if "@" in who else ActorType.ENGINE,
                           actor_id=who, action=action, entity="symbol", entity_id=canonical,
                           details=details)

    def decide(self, who: Principal, report: SymbolReport, approve: bool,
               reason: str) -> SymbolRecord:
        require(who.roles, Permission.APPROVE_SYMBOLS)
        if len(reason.strip()) < 5:
            raise ApprovalRefused("a reason of at least 5 characters is required")
        if report.broker_name is None or report.spec_hash is None:
            raise ApprovalRefused(f"{report.canonical} was not found on the account")
        if approve and report.verdict is Verdict.REJECT:
            raise ApprovalRefused(f"{report.canonical} failed verification: "
                                  + "; ".join(report.issues))
        record = SymbolRecord(
            canonical=report.canonical, broker_name=report.broker_name,
            status=SymbolStatus.APPROVED if approve else SymbolStatus.REJECTED,
            spec_hash=report.spec_hash, decided_by=who.email, decided_at=self._clock(),
            reason=reason.strip(),
        )
        self._store.save(record)
        self._log(who.email, "symbol.approved" if approve else "symbol.rejected",
                  report.canonical, broker_name=report.broker_name, spec_hash=report.spec_hash,
                  verdict=report.verdict.value, warnings=report.warnings, reason=reason)
        return record

    def tradable(self, canonical: str) -> str | None:
        """The broker name if the instrument is approved and unchanged, else None."""
        record = self._store.get(canonical)
        return record.broker_name if record and record.status is SymbolStatus.APPROVED else None

    def recheck(self, current: dict[str, SymbolInfo],
                approved_specs: dict[str, SymbolInfo] | None = None) -> list[str]:
        """Pause any approved symbol whose contract changed or vanished.

        ``current`` maps broker names to today's specs. Returns the paused
        canonical names; each pause is audited with an alert.
        """
        paused: list[str] = []
        for record in self._store.all():
            if record.status is not SymbolStatus.APPROVED:
                continue
            info = current.get(record.broker_name)
            if info is not None and spec_hash(info) == record.spec_hash:
                continue
            if info is None:
                why = ["symbol no longer offered"]
            elif approved_specs and record.broker_name in approved_specs:
                why = spec_differences(approved_specs[record.broker_name], info)
            else:
                why = ["contract fingerprint changed"]
            self._store.save(replace(record, status=SymbolStatus.PAUSED, decided_by="engine",
                                     decided_at=self._clock(),
                                     reason="contract changed: " + "; ".join(why)))
            self._log("engine", "symbol.paused", record.canonical, changes=why, alert=True)
            paused.append(record.canonical)
        return paused
