"""Export price history for backtesting, with checks and a fingerprint.

Candles are fetched in pages of up to 100,000 (MT5's limit per request),
checked (order, duplicates, impossible prices, unexpected gaps) and written as
a gzip CSV plus a JSON sidecar recording where the data came from and its
SHA-256, so a backtest can prove which data it used.

Run on the VPS:  python -m carter.sync.export --symbol EURUSD --timeframe M1 \\
                 --bars 2000000 --out exports/
Note: MT5's "Max bars in chart" option limits history depth; set it to
Unlimited in the terminal before a deep export.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from carter.gateway.models import Candle

PAGE = 100_000
STEPS = {"M1": timedelta(minutes=1), "M5": timedelta(minutes=5),
         "M15": timedelta(minutes=15), "H1": timedelta(hours=1), "H4": timedelta(hours=4),
         "D1": timedelta(days=1)}


class RateSource(Protocol):
    def rates(self, symbol: str, timeframe: str, count: int, start: int = 0) -> list[Candle]: ...


@dataclass(frozen=True)
class CandleCheck:
    count: int
    first: str | None
    last: str | None
    duplicates: int
    out_of_order: int
    bad_prices: int
    unexpected_gaps: int
    largest_gap: str | None

    @property
    def clean(self) -> bool:
        return self.duplicates == self.out_of_order == self.bad_prices == 0


def fetch_history(source: RateSource, symbol: str, timeframe: str, bars: int) -> list[Candle]:
    """Up to ``bars`` most recent candles, oldest first, without duplicates."""
    if timeframe not in STEPS:
        raise ValueError(f"unsupported timeframe {timeframe}")
    collected: dict[datetime, Candle] = {}
    start = 0
    while start < bars:
        want = min(PAGE, bars - start)
        page = source.rates(symbol, timeframe, want, start)
        for c in page:
            collected.setdefault(c.time, c)
        if len(page) < want:  # reached the start of available history
            break
        start += want
    return sorted(collected.values(), key=lambda c: c.time)


def _spans_weekend(a: datetime, b: datetime) -> bool:
    day = a
    while day <= b:
        if day.weekday() == 5:  # a Saturday lies inside the gap
            return True
        day += timedelta(days=1)
    return False


def check_candles(candles: Sequence[Candle], timeframe: str) -> CandleCheck:
    step = STEPS[timeframe]
    duplicates = out_of_order = bad = gaps = 0
    largest = timedelta(0)
    for prev, cur in zip(candles, candles[1:], strict=False):
        if cur.time == prev.time:
            duplicates += 1
        elif cur.time < prev.time:
            out_of_order += 1
        else:
            gap = cur.time - prev.time
            if gap > step and not _spans_weekend(prev.time, cur.time):
                gaps += 1
                largest = max(largest, gap)
    for c in candles:
        if not (c.low <= min(c.open, c.close) and max(c.open, c.close) <= c.high and c.low > 0):
            bad += 1
    return CandleCheck(
        count=len(candles),
        first=candles[0].time.isoformat() if candles else None,
        last=candles[-1].time.isoformat() if candles else None,
        duplicates=duplicates, out_of_order=out_of_order, bad_prices=bad,
        unexpected_gaps=gaps, largest_gap=str(largest) if gaps else None,
    )


def write_export(candles: Sequence[Candle], out_dir: Path, *, symbol: str, timeframe: str,
                 source: str, server_offset: timedelta, spec_hash: str | None) -> Path:
    """Write ``SYMBOL_TF.csv.gz`` and ``SYMBOL_TF.json``; return the CSV path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(["time_utc", "open", "high", "low", "close", "tick_volume", "spread_points"])
    for c in candles:
        writer.writerow([c.time.isoformat(), c.open, c.high, c.low, c.close, c.tick_volume,
                         c.spread_points])
    raw = text.getvalue().encode()
    csv_path = out_dir / f"{symbol}_{timeframe}.csv.gz"
    # mtime=0 keeps the file byte-for-byte reproducible for the same candles.
    with open(csv_path, "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0) as gz:
        gz.write(raw)
    check = check_candles(candles, timeframe)
    meta = {
        "symbol": symbol, "timeframe": timeframe, "source": source,
        "exported_at": datetime.now(UTC).isoformat(),
        "server_offset_seconds": int(server_offset.total_seconds()),
        "symbol_spec_hash": spec_hash, "csv_sha256": hashlib.sha256(raw).hexdigest(),
        "check": asdict(check),
    }
    (out_dir / f"{symbol}_{timeframe}.json").write_text(json.dumps(meta, indent=2) + "\n")
    return csv_path


def main(argv: list[str] | None = None) -> int:
    from carter.gateway.client import GatewayClient
    from carter.symbols.verify import spec_hash

    parser = argparse.ArgumentParser(description="Export candles for backtesting")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8710")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--timeframe", required=True, choices=sorted(STEPS))
    parser.add_argument("--bars", type=int, default=PAGE)
    parser.add_argument("--server-offset-seconds", type=int, required=True,
                        help="the offset the gateway was started with (recorded in the sidecar)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    key = os.environ.get("CARTER_GATEWAY_KEY")
    if not key:
        parser.error("set CARTER_GATEWAY_KEY")
    client = GatewayClient(args.gateway_url, key)
    try:
        account = client.account_info()
        candles = fetch_history(client, args.symbol, args.timeframe, args.bars)
        fingerprint = spec_hash(client.symbol_info(args.symbol))
    finally:
        client.close()
    path = write_export(candles, args.out, symbol=args.symbol, timeframe=args.timeframe,
                        source=f"{account.server} account {account.login}",
                        server_offset=timedelta(seconds=args.server_offset_seconds),
                        spec_hash=fingerprint)
    check = check_candles(candles, args.timeframe)
    print(f"wrote {path}: {check.count} candles {check.first} to {check.last}; "
          f"clean={check.clean}, unexpected gaps={check.unexpected_gaps}")
    return 0 if check.clean else 1


if __name__ == "__main__":
    sys.exit(main())
