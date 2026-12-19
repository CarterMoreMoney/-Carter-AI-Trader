"""Run the MT5 gateway on the Windows VPS, signed in as the ``carter`` user.

    python -m carter.gateway store-credentials   # once: type the MT5 login (hidden)
    python -m carter.gateway measure-offset      # on a weekday: record the server clock offset
    python -m carter.gateway serve               # normally started by the watchdog

The MT5 password is typed into a hidden prompt and stored encrypted (DPAPI).
It never appears on screen, in a command line, in an environment variable or
in a log.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from carter.broker.models import BrokerError
from carter.gateway.credentials import (
    GATEWAY_CONFIG_FILE,
    CredentialsError,
    UnsupportedPlatform,
    carter_home,
    ensure_gateway_key,
    load_credentials,
    save_credentials,
)
from carter.gateway.mt5_adapter import Credentials, Mt5Adapter, RealAccountRefused
from carter.sync.clock import OffsetUnreliable, measure_server_offset

HOST = "127.0.0.1"  # never 0.0.0.0: the gateway must not be reachable from outside
PORT = 8710
OFFSET_SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD")


def _require_windows() -> None:
    if sys.platform != "win32":
        raise UnsupportedPlatform("the gateway runs only on the Windows VPS")


def _load_mt5() -> Any:
    import MetaTrader5  # type: ignore[import-not-found]  # Windows-only package

    return MetaTrader5


def read_config(home: Path) -> dict[str, Any]:
    path = home / GATEWAY_CONFIG_FILE
    if not path.exists():
        raise CredentialsError(f"{path} not found; run measure-offset first")
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8-sig"))
    return data


def write_config(home: Path, **values: Any) -> Path:
    path = home / GATEWAY_CONFIG_FILE
    current = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    current.update(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    return path


def read_password_line(stream: BinaryIO) -> str:
    """One password from a pipe: UTF-8, without the line ending or a byte-order mark.

    Used by 03-carter-user.ps1, which asks for the password with PowerShell's own
    hidden prompt (pasting works there in every console) and pipes it in, so it
    never appears in a command line or an environment variable.
    """
    raw = stream.readline().decode("utf-8")
    password = raw.removeprefix("\ufeff").rstrip("\r\n")
    if not password:
        raise CredentialsError("no password was received")
    return password


def store_credentials(home: Path, login: int | None = None, server: str | None = None,
                      password_stdin: bool = False) -> int:
    print("Enter the Deriv MT5 DEMO account details. The password is hidden as you type.")
    if login is None:
        login = int(input("MT5 login number: ").strip())
    if server is None:
        server = input("MT5 server name (for example Deriv-Demo): ").strip()
    if password_stdin:
        password = read_password_line(sys.stdin.buffer)
    else:
        password = getpass.getpass("MT5 password: ")
        if password != getpass.getpass("MT5 password again: "):
            print("The passwords did not match. Nothing was saved.")
            return 1
    if not server:
        raise CredentialsError("the MT5 server name is empty")
    path = save_credentials(Credentials(login, password, server), home)
    ensure_gateway_key(home)
    print(f"Saved, encrypted for this Windows user only: {path}")
    return 0


def _adapter(home: Path, offset: timedelta) -> Mt5Adapter:
    adapter = Mt5Adapter(_load_mt5(), server_offset=offset)
    config = read_config(home) if (home / GATEWAY_CONFIG_FILE).exists() else {}
    adapter.connect(load_credentials(home), terminal_path=config.get("terminal_path"))
    return adapter


def measure_offset(home: Path) -> int:
    adapter = _adapter(home, timedelta(0))
    try:
        ticks = []
        for name in OFFSET_SYMBOLS:
            try:
                adapter.select(name)
                ticks.append(adapter.tick(name))
            except BrokerError:
                continue
        offset = measure_server_offset(ticks, datetime.now(UTC))
    finally:
        adapter.shutdown()
    path = write_config(home, server_offset_seconds=int(offset.total_seconds()),
                        offset_measured_at=datetime.now(UTC).isoformat())
    print(f"Server clock is UTC{'+' if offset >= timedelta(0) else '-'}{abs(offset)}; "
          f"saved to {path}")
    return 0


def serve(home: Path) -> int:
    import uvicorn

    from carter.gateway.server import create_gateway_app

    config = read_config(home)
    if "server_offset_seconds" not in config:
        raise CredentialsError("no server clock offset recorded; run measure-offset first")
    adapter = _adapter(home, timedelta(seconds=int(config["server_offset_seconds"])))
    account = adapter.account_info()
    status = adapter.terminal_status()
    print(f"Connected read-only to {account.login} on {account.server} "
          f"({account.trade_mode.value}); terminal build {status.build}")
    uvicorn.run(create_gateway_app(adapter, ensure_gateway_key(home)), host=HOST, port=PORT,
                log_level="warning", access_log=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m carter.gateway")
    parser.add_argument("command", choices=["store-credentials", "measure-offset", "serve"])
    parser.add_argument("--login", type=int, help="store-credentials: MT5 login number")
    parser.add_argument("--server", help="store-credentials: MT5 server name")
    parser.add_argument("--password-stdin", action="store_true",
                        help="store-credentials: read the password from standard input (one line)")
    args = parser.parse_args(argv)
    try:
        _require_windows()
        home = carter_home()
        if args.command == "store-credentials":
            return store_credentials(home, args.login, args.server, args.password_stdin)
        if args.command == "measure-offset":
            return measure_offset(home)
        return serve(home)
    except RealAccountRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3
    except (UnsupportedPlatform, CredentialsError, OffsetUnreliable, BrokerError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    sys.exit(main())
