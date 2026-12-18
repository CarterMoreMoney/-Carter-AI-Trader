from __future__ import annotations

from datetime import timedelta
from typing import Any

from carter.ops.watchdog import State, Watchdog
from tests.support import ManualClock


class FakeProcess:
    def __init__(self) -> None:
        self.code: int | None = None
        self.terminated = False

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.terminated = True
        self.code = 1

    def wait(self, timeout: float | None = None) -> int:
        return self.code or 0


class Rig:
    def __init__(self) -> None:
        self.clock = ManualClock()
        self.processes: list[FakeProcess] = []
        self.health = True
        self.alerts: list[tuple[str, dict[str, Any]]] = []
        self.dog = Watchdog(start=self.start, healthy=lambda: self.health,
                            alert=lambda k, d: self.alerts.append((k, d)), clock=self.clock)

    def start(self) -> FakeProcess:
        p = FakeProcess()
        self.processes.append(p)
        return p

    def tick(self, seconds: float = 5) -> State:
        self.clock.advance(seconds=seconds)
        return self.dog.step()

    def kinds(self) -> list[str]:
        return [k for k, _ in self.alerts]


def test_starts_and_reports_healthy() -> None:
    r = Rig()
    assert r.dog.step() is State.STARTING and len(r.processes) == 1
    assert r.tick() is State.HEALTHY
    assert r.kinds() == ["gateway_healthy"]


def test_startup_grace_then_restart_after_three_failed_checks() -> None:
    r = Rig()
    r.dog.step()
    r.health = False
    for _ in range(10):  # 50 s: still inside the 90 s login grace
        assert r.tick() is State.STARTING
    r.tick(45)  # grace over
    r.tick()
    assert r.tick() is State.BACKING_OFF
    assert r.processes[0].terminated and r.alerts[-1][1]["in_seconds"] == 10


def test_crash_restarts_with_backoff() -> None:
    r = Rig()
    r.dog.step()
    r.tick()
    r.processes[0].code = 1  # gateway died
    assert r.tick() is State.BACKING_OFF
    assert r.tick(5) is State.BACKING_OFF and len(r.processes) == 1  # still waiting 10 s
    assert r.tick(5) is State.STARTING and len(r.processes) == 2
    r.tick()
    r.processes[1].code = 1
    r.tick()
    assert r.alerts[-1][1]["in_seconds"] == 30  # second restart backs off longer


def test_crash_loop_halts_and_alerts() -> None:
    r = Rig()
    for _ in range(3):
        r.dog.step()
        r.processes[-1].code = 1
        r.tick()
        r.tick(60)
    r.processes[-1].code = 1
    assert r.tick() is State.HALTED
    assert r.kinds()[-1] == "gateway_crash_loop" and r.alerts[-1][1]["alert"] is True
    assert r.tick(3600) is State.HALTED  # stays down until a person acts
    assert len(r.processes) == 4  # the first start plus 3 restarts, then it halted


def test_old_restarts_fall_out_of_the_window() -> None:
    r = Rig()
    for _ in range(5):
        r.dog.step()
        r.processes[-1].code = 1
        r.tick()
        r.clock.advance(minutes=20)  # each crash far apart: never a loop
    assert r.dog.state is not State.HALTED
    assert all(k != "gateway_crash_loop" for k in r.kinds())
    assert timedelta(minutes=15) == r.dog.policy.crash_loop_window
