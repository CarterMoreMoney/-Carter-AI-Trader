from __future__ import annotations

import pytest

from carter.db.migrate import Psql
from tests.db.conftest import expect_refused
from tests.db.test_postgres_sql import _call

pytestmark = pytest.mark.db


def test_snapshot_statements_and_rules(db: Psql) -> None:
    ts = "2026-12-18T12:00:00Z"
    out = db.run_script("BEGIN;\n" + "".join([
        _call("SNAPSHOT_INSERT", ts, 12345678, "Deriv-Demo", "10000.00", "0.00", "9999.70",
              "2.20", "9997.50", "454531.82", 1, "100.0000", "99.7000"),
        _call("SNAPSHOT_LATEST"),
    ]) + "COMMIT;\n")
    assert "Deriv-Demo\t10000.00" in out
    expect_refused(db, "UPDATE account_snapshots SET equity = 1", "append-only")
    expect_refused(db, "DELETE FROM account_snapshots", "append-only")
    expect_refused(
        db,
        "INSERT INTO account_snapshots (ts, login, server, balance, credit, equity, margin, "
        "free_margin, margin_level, open_positions, ledger_balance, ledger_equity) VALUES "
        "(now(), 1, 's', 1, 0, 1, 0, 1, 50, 0, 100, 100)",
        "account_snapshots_check",
    )
