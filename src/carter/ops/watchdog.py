"""Keep the gateway running, and stop restarting it if it keeps crashing.

Every few seconds the watchdog checks that the gateway process is alive and
answering, and that MT5 reports a broker connection. After repeated failures
it restarts the gateway (which relaunches and logs in the terminal), backing
off 10 s, 30 s, then 60 s. Three restarts within 15 minutes is a crash loop:
the watchdog stops, raises an alert, and waits for a person.

Alerts are appended to ``alerts.jsonl`` in Carter's home folder; Phase 8 sends
them to your phone.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol


class ProcessHandle(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


class State(StrEnum):
    STARTING = "STARTING"
    HEALTHY = "HEALTHY"
    UNHEALTHY = "UNHEALTHY"
    BACKING_OFF = "BACKING_OFF"
    HALTED = "HALTED"  # crash loop: needs a person


@dataclass(frozen=True)
class Policy:
    failures_before_restart: int = 3
    backoff: tuple[timedelta, ...] = (timedelta(seconds=10), timedelta(seconds=30),
                                      timedelta(seconds=60))
    crash_loop_restarts: int = 3
    crash_loop_window: timedelta = timedelta(minutes=15)
    startup_grace: timedelta = timedelta(seconds=90)  # time to launch and log in MT5


AlertSink = Callable[[str, dict[str, Any]], None]


def jsonl_alerts(path: Path, clock: Callable[[], datetime]) -> AlertSink:
    def write(kind: str, details: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": clock().isoformat(), "kind": kind, **details}) + "\n")
    return write


@dataclass
class Watchdog:
    start: Callable[[], ProcessHandle]
    healthy: Callable[[], bool]  # gateway answers and MT5 is connected
    alert: AlertSink
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    policy: Policy = Policy()

    state: State = State.STARTING
    process: ProcessHandle | None = None
    failures: int = 0
    started_at: datetime | None = None
    retry_at: datetime | None = None
    restarts: deque[datetime] = field(default_factory=deque)

    def _launch(self) -> None:
        self.process = self.start()
        self.started_at = self.clock()
        self.failures = 0
        self.state = State.STARTING

    def _stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=15)
            except Exception as exc:  # noqa: BLE001 - a stuck process is replaced regardless
                self.alert("gateway_stuck", {"error": str(exc), "alert": True})
        self.process = None

    def _schedule_restart(self, reason: str) -> None:
        now = self.clock()
        self._stop()
        while self.restarts and now - self.restarts[0] > self.policy.crash_loop_window:
            self.restarts.popleft()
        if len(self.restarts) >= self.policy.crash_loop_restarts:
            self.state = State.HALTED
            self.alert("gateway_crash_loop", {
                "reason": reason, "restarts": len(self.restarts), "alert": True,
                "action": "watchdog stopped; trading stays on hold until a person checks"})
            return
        delay = self.policy.backoff[min(len(self.restarts), len(self.policy.backoff) - 1)]
        self.restarts.append(now)
        self.retry_at = now + delay
        self.state = State.BACKING_OFF
        self.alert("gateway_restarting", {"reason": reason, "in_seconds": int(delay.total_seconds()),
                                          "alert": True})

    def step(self) -> State:
        """One supervision tick; call every few seconds."""
        now = self.clock()
        if self.state is State.HALTED:
            return self.state
        if self.process is None:
            if self.retry_at is None or now >= self.retry_at:
                self._launch()
            return self.state
        if self.process.poll() is not None:
            self._schedule_restart(f"gateway exited with code {self.process.poll()}")
            return self.state
        if self.healthy():
            if self.state is not State.HEALTHY:
                self.alert("gateway_healthy", {"alert": False})
            self.state, self.failures = State.HEALTHY, 0
            return self.state
        in_grace = (self.state is State.STARTING and self.started_at is not None
                    and now - self.started_at < self.policy.startup_grace)
        if in_grace:
            return self.state
        self.failures += 1
        self.state = State.UNHEALTHY
        if self.failures >= self.policy.failures_before_restart:
            self._schedule_restart(f"unhealthy for {self.failures} checks in a row")
        return self.state
