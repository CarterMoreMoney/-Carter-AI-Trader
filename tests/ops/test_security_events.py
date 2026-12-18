from __future__ import annotations

from datetime import UTC, datetime, timedelta

from carter.ops.security_events import evaluate, parse_events

T0 = datetime(2026, 12, 18, 12, tzinfo=UTC)


def event(record: int, event_id: int, at: datetime, **data: str) -> str:
    stamp = at.strftime("%Y-%m-%dT%H:%M:%S.") + "1234567Z"  # Windows writes 7 digits
    fields = "".join(f'<Data Name="{k}">{v}</Data>' for k, v in data.items())
    return (
        '<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System>'
        f"<EventID>{event_id}</EventID><TimeCreated SystemTime='{stamp}'/>"
        f"<EventRecordID>{record}</EventRecordID></System><EventData>{fields}</EventData></Event>"
    )


def test_parses_wevtutil_xml() -> None:
    [e] = parse_events(event(7, 4624, T0, LogonType="10", TargetUserName="carter",
                             IpAddress="100.64.0.2"))
    assert (e.record_id, e.event_id) == (7, 4624)
    assert e.time == T0.replace(microsecond=123456)
    assert e.data["LogonType"] == "10"


def test_five_failed_sign_ins_in_ten_minutes_alert_once() -> None:
    xml = "".join(event(i, 4625, T0 + timedelta(minutes=i), TargetUserName="admin",
                        IpAddress="203.0.113.9") for i in range(1, 6))
    reported: set[int] = set()
    [alert] = evaluate(parse_events(xml), reported)
    assert alert.kind == "failed_logins" and "5 failed sign-ins" in alert.message
    assert "203.0.113.9" in alert.message
    assert evaluate(parse_events(xml), reported) == []  # not repeated


def test_four_failures_or_spread_out_failures_do_not_alert() -> None:
    four = "".join(event(i, 4625, T0 + timedelta(minutes=i)) for i in range(4))
    assert evaluate(parse_events(four), set()) == []
    spread = "".join(event(i, 4625, T0 + timedelta(minutes=5 * i)) for i in range(5))
    assert evaluate(parse_events(spread), set()) == []


def test_rdp_sign_in_new_user_and_admin_group_change_alert() -> None:
    xml = (event(1, 4624, T0, LogonType="10", TargetUserName="carter", IpAddress="100.64.0.2")
           + event(2, 4624, T0, LogonType="2", TargetUserName="carter")  # console: no alert
           + event(3, 4720, T0, TargetUserName="intruder")
           + event(4, 4732, T0, TargetUserName="Administrators"))
    reported: set[int] = set()
    kinds = [a.kind for a in evaluate(parse_events(xml), reported)]
    assert kinds == ["remote_desktop_login", "user_created", "group_membership_added"]
    assert evaluate(parse_events(xml), reported) == []
