"""Suspicious-login alerts from the Windows Security event log.

The watchdog reads recent events with ``wevtutil`` and raises an alert for:

- 5 or more failed sign-ins (event 4625) within 10 minutes;
- any remote-desktop sign-in (event 4624 with logon type 10);
- a new user account (event 4720);
- anyone added to a security group such as Administrators (event 4732).

Each event is reported once (tracked by its record number).
"""

from __future__ import annotations

import os
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}
WATCHED = (4624, 4625, 4720, 4732)
FAILED_LOGIN_THRESHOLD = 5
FAILED_LOGIN_WINDOW = timedelta(minutes=10)
WEVTUTIL_QUERY = "*[System[(" + " or ".join(f"EventID={i}" for i in WATCHED) + ")]]"


@dataclass(frozen=True)
class SecurityEvent:
    record_id: int
    event_id: int
    time: datetime
    data: dict[str, str]


@dataclass(frozen=True)
class SecurityAlert:
    kind: str
    message: str
    record_ids: tuple[int, ...]


def _parse_time(stamp: str) -> datetime:
    """Windows writes 7 fractional digits ("...:00.1234567Z"); Python takes 6."""
    text = stamp.rstrip("Z")
    if "." in text:
        head, frac = text.split(".", 1)
        text = f"{head}.{frac[:6].ljust(6, '0')}"
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def parse_events(xml_text: str) -> list[SecurityEvent]:
    """Parse ``wevtutil qe ... /f:xml`` output (a sequence of <Event> elements)."""
    root = ET.fromstring(f"<Events>{xml_text}</Events>")  # noqa: S314 - local, trusted source
    events: list[SecurityEvent] = []
    for ev in root.findall("e:Event", NS):
        system = ev.find("e:System", NS)
        if system is None:
            continue
        event_id = int(system.findtext("e:EventID", default="0", namespaces=NS))
        record = int(system.findtext("e:EventRecordID", default="0", namespaces=NS))
        created = system.find("e:TimeCreated", NS)
        stamp = created.get("SystemTime", "") if created is not None else ""
        when = _parse_time(stamp)
        data = {d.get("Name", ""): (d.text or "") for d in ev.findall("e:EventData/e:Data", NS)}
        events.append(SecurityEvent(record, event_id, when, data))
    return sorted(events, key=lambda e: e.record_id)


def evaluate(events: Iterable[SecurityEvent], already_reported: set[int]) -> list[SecurityAlert]:
    """Alerts for events not yet reported. Adds what it reports to ``already_reported``."""
    fresh = [e for e in events if e.record_id not in already_reported]
    alerts: list[SecurityAlert] = []
    failures = [e for e in fresh if e.event_id == 4625]
    for i, first in enumerate(failures):
        window = [f for f in failures[i:] if f.time - first.time <= FAILED_LOGIN_WINDOW]
        if len(window) >= FAILED_LOGIN_THRESHOLD:
            users = sorted({f.data.get("TargetUserName", "?") for f in window})
            sources = sorted({f.data.get("IpAddress", "?") for f in window})
            alerts.append(SecurityAlert(
                "failed_logins",
                f"{len(window)} failed sign-ins in 10 minutes for {', '.join(users)} "
                f"from {', '.join(sources)}",
                tuple(f.record_id for f in window)))
            break
    for e in fresh:
        if e.event_id == 4624 and e.data.get("LogonType") == "10":
            alerts.append(SecurityAlert(
                "remote_desktop_login",
                f"remote desktop sign-in as {e.data.get('TargetUserName', '?')} "
                f"from {e.data.get('IpAddress', '?')}", (e.record_id,)))
        elif e.event_id == 4720:
            alerts.append(SecurityAlert(
                "user_created", f"new Windows user created: {e.data.get('TargetUserName', '?')}",
                (e.record_id,)))
        elif e.event_id == 4732:
            alerts.append(SecurityAlert(
                "group_membership_added",
                f"account added to group {e.data.get('TargetUserName', '?')}", (e.record_id,)))
    for a in alerts:
        already_reported.update(a.record_ids)
    # Failed sign-ins below the threshold stay unreported so they can still add up.
    already_reported.update(e.record_id for e in fresh if e.event_id != 4625)
    return alerts


def read_recent_events(count: int = 200) -> str:  # pragma: no cover - Windows only
    wevtutil = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "wevtutil.exe")
    out = subprocess.run(  # noqa: S603 - fixed arguments, full system path
        [wevtutil, "qe", "Security", f"/q:{WEVTUTIL_QUERY}", "/f:xml", "/rd:true",
         f"/c:{count}"],
        capture_output=True, text=True, check=True,
    )
    return out.stdout
