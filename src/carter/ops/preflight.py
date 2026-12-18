"""Preflight checklist: everything that must be true before Carter may trade.

Each check returns a result; a check that crashes counts as failed. The engine
(Phase 4) runs this after every start and stays in STARTUP_HOLD until every
required check passes. In Phase 2 it can be run by hand to confirm the VPS
is set up correctly: ``python -m carter.ops preflight``.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from carter.broker.models import AccountTradeMode
from carter.db.migrate import Psql, applied_migrations, discover
from carter.trading_state import KillSwitch, TradingStateStore

if TYPE_CHECKING:  # type hints only; keeps this module importable without httpx
    from carter.gateway.client import GatewayClient
    from carter.symbols.registry import SymbolRegistry
    from carter.sync.account import AccountSync

MAX_CLOCK_DRIFT_SECONDS = 2.0
MAX_TICK_AGE = timedelta(seconds=60)
MIN_FREE_DISK_GB = 5


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    required: bool = True


@dataclass(frozen=True)
class PreflightReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.ok for r in self.results if r.required)

    def failures(self) -> list[CheckResult]:
        return [r for r in self.results if r.required and not r.ok]

    def render(self) -> str:
        lines = [f"Preflight {'PASSED' if self.passed else 'FAILED'}"]
        for r in self.results:
            mark = "ok  " if r.ok else ("FAIL" if r.required else "warn")
            lines.append(f"  [{mark}] {r.name}: {r.detail}")
        return "\n".join(lines)


Check = Callable[[], CheckResult]


def run_checks(checks: Iterable[tuple[str, Check, bool]]) -> PreflightReport:
    results: list[CheckResult] = []
    for name, check, required in checks:
        try:
            result = check()
            results.append(CheckResult(name, result.ok, result.detail, required))
        except Exception as exc:  # noqa: BLE001 - any crash is a failed check
            results.append(CheckResult(name, False, f"check crashed: {exc}", required))
    return PreflightReport(results)


def fx_market_open(now: datetime) -> bool:
    """Conservative: closed from Friday 21:00 to Sunday 22:00 UTC."""
    wd, t = now.weekday(), now.hour + now.minute / 60
    if wd == 5:
        return False
    if wd == 4 and t >= 21:
        return False
    return not (wd == 6 and t < 22)


_W32TM_OFFSET = re.compile(r",\s*([+-]\d+(?:\.\d+)?)s\s*$")


def parse_w32tm_offset(text: str) -> float:
    """Offset in seconds from ``w32tm /stripchart /samples:1 /dataonly`` output."""
    for line in reversed(text.strip().splitlines()):
        match = _W32TM_OFFSET.search(line)
        if match:
            return float(match.group(1))
    raise ValueError("no time offset found in w32tm output")


# -- individual checks -----------------------------------------------------------------


def check_migrations(db: Psql, migrations_dir: Path | None = None) -> CheckResult:
    files = discover(migrations_dir) if migrations_dir else discover()
    applied = applied_migrations(db)
    missing = [m.path.name for m in files if m.version not in applied]
    edited = [m.path.name for m in files
              if m.version in applied and applied[m.version][1] != m.checksum]
    if missing or edited:
        return CheckResult("database", False, f"pending {missing}, edited {edited}")
    return CheckResult("database", True, f"{len(files)} migrations applied and unchanged")


def check_clock(read_offset_seconds: Callable[[], float]) -> CheckResult:
    offset = read_offset_seconds()
    ok = abs(offset) < MAX_CLOCK_DRIFT_SECONDS
    return CheckResult("clock", ok, f"Windows clock is {offset:+.3f} s from internet time")


def check_gateway(client: GatewayClient) -> CheckResult:
    if not client.health():
        return CheckResult("gateway", False, "gateway is not answering")
    status = client.terminal_status()
    if not status.connected:
        return CheckResult("gateway", False, "MT5 terminal is not connected to the broker")
    return CheckResult("gateway", True, f"answering; MT5 build {status.build} connected")


def check_account(client: GatewayClient, login: int, server: str) -> CheckResult:
    a = client.account_info()  # the gateway itself refuses non-demo accounts
    if a.trade_mode is not AccountTradeMode.DEMO:
        return CheckResult("account", False, f"{a.trade_mode.value} account, demo required")
    if (a.login, a.server) != (login, server):
        return CheckResult("account", False,
                           f"logged in to {a.login} on {a.server}, expected {login} on {server}")
    return CheckResult("account", True, f"demo account {a.login} on {a.server}")


def check_algo_trading(client: GatewayClient) -> CheckResult:
    ok = client.terminal_status().trade_allowed and client.account_info().trade_allowed
    return CheckResult("algo trading", ok, "allowed" if ok else
                       "Algo Trading is off in MT5 (needed from Phase 4)")


def check_prices(client: GatewayClient, symbols: Sequence[str], now: datetime) -> CheckResult:
    if not fx_market_open(now):
        return CheckResult("prices", True, "market closed; price freshness not checked")
    stale = [s for s in symbols if now - client.tick(s).time > MAX_TICK_AGE]
    if stale:
        return CheckResult("prices", False, f"no fresh price for {', '.join(stale)}")
    return CheckResult("prices", True, f"fresh prices for {len(symbols)} symbol(s)")


def check_symbols(registry: SymbolRegistry, client: GatewayClient) -> CheckResult:
    paused = registry.recheck({s.name: s for s in client.symbols()})
    if paused:
        return CheckResult("symbols", False, f"contract changed, paused: {', '.join(paused)}")
    return CheckResult("symbols", True, "approved contracts unchanged")


def check_reconciliation(sync: AccountSync) -> CheckResult:
    result = sync.sync()
    if not result.ok:
        return CheckResult("ledger", False, "; ".join(result.report.issues))
    return CheckResult("ledger", True, f"reconciled {result.deals_seen} deals to the cent")


def check_stops(client: GatewayClient, carter_magics: frozenset[int]) -> CheckResult:
    unprotected = [p.ticket for p in client.positions()
                   if p.magic in carter_magics and p.sl is None]
    if unprotected:
        return CheckResult("stops", False, f"positions without a stop-loss: {unprotected}")
    return CheckResult("stops", True, "every Carter position has a stop-loss")


def check_kill_switch(store: TradingStateStore) -> CheckResult:
    state = store.get()
    ok = state.kill_switch is KillSwitch.OFF
    return CheckResult("kill switch", ok, f"{state.kill_switch.value}"
                       + ("" if ok else f" ({state.reason})"))


def check_disk(path: Path) -> CheckResult:
    free_gb = shutil.disk_usage(path).free / 1024**3
    ok = free_gb >= MIN_FREE_DISK_GB
    return CheckResult("disk", ok, f"{free_gb:.1f} GB free (minimum {MIN_FREE_DISK_GB} GB)")
