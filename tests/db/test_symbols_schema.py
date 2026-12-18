from __future__ import annotations

import pytest

from carter.db.migrate import Psql
from tests.db.conftest import expect_refused
from tests.db.test_postgres_sql import _call

pytestmark = pytest.mark.db
H = "a" * 64


def test_symbol_statements_and_constraints(db: Psql) -> None:
    ts = "2026-12-18T12:00:00Z"
    out = db.run_script("BEGIN;\n" + "".join([
        _call("SYMBOL_UPSERT", "EURUSD", "EURUSD", "APPROVED", H, "a@example.com", ts,
              "reviewed the report"),
        _call("SYMBOL_UPSERT", "EURUSD", "EURUSD", "PAUSED", H, "engine", ts,
              "contract changed: x"),
        _call("SYMBOL_GET", "EURUSD"),
        _call("SYMBOL_ALL"),
        _call("SPEC_RECORD", "EURUSD", H, '{"name": "EURUSD"}'),
        _call("SPEC_RECORD", "EURUSD", H, '{"name": "EURUSD"}'),  # same version: ignored
    ]) + "SELECT count(*) FROM symbol_specs;\nCOMMIT;\n")
    assert "PAUSED" in out and out.strip().endswith("1")
    expect_refused(db, "UPDATE symbol_specs SET spec = '{}'", "append-only")
    expect_refused(db, "DELETE FROM symbol_specs", "append-only")
    expect_refused(db, "INSERT INTO symbols VALUES ('eurusd','x','APPROVED',"
                   f"'{H}','a',now(),'reviewed')", "symbols_canonical_check")
    expect_refused(db, "INSERT INTO symbols VALUES ('GBPUSD','EURUSD','APPROVED',"
                   f"'{H}','a',now(),'reviewed')", "symbols_broker_name_key")
    expect_refused(db, "INSERT INTO symbols VALUES ('GBPUSD','GBPUSD','LIVE',"
                   f"'{H}','a',now(),'reviewed')", "symbols_status_check")
