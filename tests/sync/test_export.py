from __future__ import annotations

import gzip
import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from carter.gateway.fake_mt5 import FakeMt5
from carter.gateway.models import Candle
from carter.gateway.mt5_adapter import Credentials, Mt5Adapter
from carter.sync import export
from carter.sync.export import check_candles, fetch_history, write_export

FRI = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)


def make_rates() -> list[dict[str, float]]:
    """M1 candles: Friday evening, a weekend gap, Sunday night, one missing minute."""
    times = [FRI + timedelta(minutes=i) for i in range(60)]
    sunday = datetime(2026, 12, 13, 22, 0, tzinfo=UTC)
    times += [sunday + timedelta(minutes=i) for i in range(190) if i != 100]
    return [{"time": t.timestamp(), "open": 1.1, "high": 1.1003, "low": 1.0998,
             "close": 1.1001, "tick_volume": 10, "spread": 8} for t in times]


def adapter() -> Mt5Adapter:
    mt5 = FakeMt5()
    mt5.rates["EURUSD"] = make_rates()
    a = Mt5Adapter(mt5)
    a.connect(Credentials(1, "pw", "Deriv-Demo"))
    return a


def test_paged_fetch_returns_everything_once_and_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "PAGE", 100)
    candles = fetch_history(adapter(), "EURUSD", "M1", 1000)  # asks for more than exists
    assert len(candles) == 249
    assert [c.time for c in candles] == sorted({c.time for c in candles})
    limited = fetch_history(adapter(), "EURUSD", "M1", 150)
    assert len(limited) == 150 and limited[-1].time == candles[-1].time


def test_checks_find_real_gaps_but_not_weekends() -> None:
    check = check_candles(fetch_history(adapter(), "EURUSD", "M1", 1000), "M1")
    assert check.clean and check.unexpected_gaps == 1 and check.largest_gap == "0:02:00"


def test_bad_prices_duplicates_and_disorder_are_flagged() -> None:
    t = FRI
    c = Candle(t, D("1.1"), D("1.2"), D("1.0"), D("1.1"), 1, 1)
    broken = Candle(t + timedelta(minutes=1), D("1.1"), D("1.05"), D("1.0"), D("1.1"), 1, 1)
    check = check_candles([c, c, broken, c], "M1")
    assert check.duplicates == 1 and check.out_of_order == 1 and check.bad_prices == 1
    assert not check.clean


def test_export_files_are_fingerprinted_and_reproducible(tmp_path: Path) -> None:
    candles = fetch_history(adapter(), "EURUSD", "M1", 1000)
    kwargs = dict(symbol="EURUSD", timeframe="M1", source="Deriv-Demo account 1",
                  server_offset=timedelta(hours=2), spec_hash="ab" * 32)
    path = write_export(candles, tmp_path / "a", **kwargs)  # type: ignore[arg-type]
    again = write_export(candles, tmp_path / "b", **kwargs)  # type: ignore[arg-type]
    assert path.read_bytes() == again.read_bytes()
    meta = json.loads((tmp_path / "a" / "EURUSD_M1.json").read_text())
    raw = gzip.decompress(path.read_bytes())
    assert meta["csv_sha256"] == hashlib.sha256(raw).hexdigest()
    assert meta["server_offset_seconds"] == 7200 and meta["check"]["count"] == 249
    lines = raw.decode().splitlines()
    assert lines[0].startswith("time_utc,open") and len(lines) == 250
    assert lines[1].startswith("2026-12-11T20:00:00+00:00,1.10000,1.10030")
