"""Write the symbol verification report: ``python -m carter.symbols --out report.md``.

Runs on the VPS against the gateway. The gateway key comes from the
``CARTER_GATEWAY_KEY`` environment variable, never from the command line.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from carter.gateway.client import GatewayClient
from carter.symbols.report import render_markdown
from carter.symbols.verify import verify_symbols


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Carter's instruments on the broker")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8710")
    parser.add_argument("--suffix", default="", help='symbol suffix: "" Standard, ".0" Zero Spread')
    parser.add_argument("--ledger", default="100", help="ledger size for feasibility, in USD")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    key = os.environ.get("CARTER_GATEWAY_KEY")
    if not key:
        parser.error("set CARTER_GATEWAY_KEY")
    client = GatewayClient(args.gateway_url, key)
    try:
        account = client.account_info()
        now = datetime.now(UTC)
        reports = verify_symbols(client, now=now, ledger=Decimal(args.ledger),
                                 name_suffix=args.suffix)
        text = render_markdown(reports, account=f"{account.login} on {account.server}",
                               generated_at=now, ledger=Decimal(args.ledger))
    finally:
        client.close()
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out}: " + ", ".join(f"{r.canonical} {r.verdict.value}" for r in reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
