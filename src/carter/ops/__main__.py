"""Operator commands on the Windows VPS (run as the ``carter`` user).

    python -m carter.ops watchdog    # started at sign-in by Task Scheduler
    python -m carter.ops preflight   # the full checklist; exit code 0 only if it passes
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from carter.config import STRATEGY_MAGICS
from carter.gateway.credentials import UnsupportedPlatform, carter_home, load_gateway_key
from carter.ops.preflight import PreflightReport

GATEWAY_URL = "http://127.0.0.1:8710"


def _now() -> datetime:
    return datetime.now(UTC)


def watchdog(home: Path) -> int:  # pragma: no cover - runs on the VPS
    from carter.gateway.client import GatewayClient
    from carter.ops import security_events as sec
    from carter.ops.watchdog import Watchdog, jsonl_alerts

    alert = jsonl_alerts(home / "alerts.jsonl", _now)
    client = GatewayClient(GATEWAY_URL, load_gateway_key(home), timeout_s=5)
    log = (home / "gateway.log").open("a", encoding="utf-8")

    def start() -> subprocess.Popen[bytes]:
        return subprocess.Popen(  # noqa: S603 - fixed arguments
            [sys.executable, "-m", "carter.gateway", "serve"], stdout=log, stderr=log)

    def healthy() -> bool:
        try:
            return client.health() and client.terminal_status().connected
        except Exception:  # noqa: BLE001 - any failure counts as unhealthy
            return False

    dog = Watchdog(start=start, healthy=healthy, alert=alert, clock=_now)
    reported: set[int] = set()
    sec.evaluate(sec.parse_events(sec.read_recent_events()), reported)  # baseline, no alerts
    next_scan = 0.0
    while True:
        dog.step()
        if time.monotonic() >= next_scan:
            try:
                for a in sec.evaluate(sec.parse_events(sec.read_recent_events()), reported):
                    alert(a.kind, {"message": a.message, "alert": True})
            except Exception as exc:  # noqa: BLE001 - keep supervising
                alert("security_scan_failed", {"error": str(exc), "alert": True})
            next_scan = time.monotonic() + 60
        time.sleep(5)


def preflight(home: Path) -> PreflightReport:  # pragma: no cover - runs on the VPS
    from carter.audit.log import AuditWriter
    from carter.db.migrate import Psql
    from carter.db.postgres import (
        Database,
        PostgresAuditStore,
        PostgresLedgerStore,
        PostgresSnapshotStore,
        PostgresSymbolStore,
        PostgresTradingStateStore,
    )
    from carter.gateway.client import GatewayClient
    from carter.gateway.credentials import load_credentials
    from carter.ledger.ledger import VirtualLedger
    from carter.ops import preflight as pf
    from carter.symbols.registry import SymbolRegistry
    from carter.sync.account import AccountSync

    url = os.environ["CARTER_DATABASE_URL"]
    db = Database(url)
    audit = AuditWriter(PostgresAuditStore(db))
    client = GatewayClient(GATEWAY_URL, load_gateway_key(home), timeout_s=10)
    creds = load_credentials(home)
    registry = SymbolRegistry(PostgresSymbolStore(db), audit)
    magics = frozenset(STRATEGY_MAGICS.values())
    ledger = VirtualLedger(PostgresLedgerStore(db), audit, magics)
    sync = AccountSync(client, ledger, PostgresSnapshotStore(db))
    approved = [r.broker_name for r in PostgresSymbolStore(db).all()
                if registry.tradable(r.canonical)]

    def w32tm() -> float:
        w32tm_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                 "w32tm.exe")
        out = subprocess.run(  # noqa: S603 - fixed arguments, full system path
            [w32tm_exe, "/stripchart", "/computer:time.windows.com", "/samples:1", "/dataonly"],
            capture_output=True, text=True, check=True).stdout
        return pf.parse_w32tm_offset(out)

    return pf.run_checks([
        ("database", lambda: pf.check_migrations(Psql(url)), True),
        ("clock", lambda: pf.check_clock(w32tm), True),
        ("gateway", lambda: pf.check_gateway(client), True),
        ("account", lambda: pf.check_account(client, creds.login, creds.server), True),
        ("algo trading", lambda: pf.check_algo_trading(client), False),
        ("prices", lambda: pf.check_prices(client, approved, _now()), True),
        ("symbols", lambda: pf.check_symbols(registry, client), True),
        ("ledger", lambda: pf.check_reconciliation(sync), True),
        ("stops", lambda: pf.check_stops(client, magics), True),
        ("kill switch", lambda: pf.check_kill_switch(PostgresTradingStateStore(db)), True),
        ("disk", lambda: pf.check_disk(home), True),
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m carter.ops")
    parser.add_argument("command", choices=["watchdog", "preflight"])
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        print("error: this command runs on the Windows VPS", file=sys.stderr)
        return 2
    try:
        home = carter_home()
    except UnsupportedPlatform as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.command == "watchdog":
        return watchdog(home)
    report = preflight(home)
    print(report.render())
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
