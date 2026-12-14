"""Check every SQL statement used by carter.db.postgres against the real schema.

The statements are executed through psql's ``\\bind`` (real server-side
parameters), so this runs wherever psql is available, even without the Python
driver. The driver-level tests in test_postgres_stores.py cover the rest.
"""

from __future__ import annotations

import ast
import re
import uuid
from pathlib import Path

import pytest

from carter.db.migrate import MigrationError, Psql

pytestmark = pytest.mark.db

SOURCE = Path(__file__).resolve().parents[2] / "src" / "carter" / "db" / "postgres.py"


def _constants() -> dict[str, str]:
    """Evaluate the module-level SQL string constants without importing psycopg."""
    tree = ast.parse(SOURCE.read_text())
    env: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id.isupper():
                env[target.id] = eval(compile(ast.Expression(node.value), "sql", "eval"), {}, env)  # noqa: S307
    return env


SQL = _constants()


def _q(value: object) -> str:
    # psql processes backslash escapes inside quoted meta-command arguments.
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def _call(name: str, *params: object) -> str:
    sql = SQL[name]
    count = sql.count("%s")
    assert count == len(params), f"{name}: {count} placeholders, {len(params)} values"
    n = iter(range(1, count + 1))
    numbered = re.sub(r"%s", lambda _: f"${next(n)}", sql)
    flat = " ".join(numbered.split())
    if params:
        return f"{flat} \\bind {' '.join(_q(p) for p in params)} \\g\n"
    return f"{flat} \\g\n"


def test_every_statement_runs_against_the_schema(db: Psql) -> None:
    uid, t1, t2, fam = (uuid.uuid4() for _ in range(4))
    ts = "2026-12-14T12:00:00Z"
    later = "2026-12-28T12:00:00Z"
    script = "BEGIN;\n" + "".join([
        _call("INSERT_USER", uid, "a@example.com", "scrypt$1$2$3$x$y", "\\x0102", 5, "t", 0, 0, ts),
        _call("INSERT_USER_ROLE", uid, "admin"),
        _call("INSERT_USER_ROLE", uid, "viewer"),
        _call("SELECT_USER_BY_ID", uid),
        _call("SELECT_USER_BY_EMAIL", "a@example.com"),
        _call("UPDATE_USER", "a@example.com", "scrypt$1$2$3$x$z", "\\x0304", 6, "t", 1, 0, ts, uid),
        _call("DELETE_USER_ROLES", uid),
        _call("INSERT_USER_ROLE", uid, "trader"),
        _call("INSERT_REFRESH", t1, uid, fam, "\\x" + "aa" * 32, "ipad", ts, later, ts, t1),
        _call("INSERT_REFRESH", t2, uid, fam, "\\x" + "bb" * 32, "ipad", ts, later, ts, t2),
        _call("SELECT_REFRESH_BY_HASH", "\\x" + "aa" * 32),
        _call("REVOKE_FOR_ROTATION", ts, t2, t1),
        _call("REVOKE_FAMILY", ts, fam),
        _call("FAMILY_ACTIVE", fam, ts),
        _call("DEVICES_FOR", uid),
        _call("AUDIT_INSERT", 1, ts, "user", "a@example.com", "test.event", "user", str(uid),
              '{"k": "v"}', "0" * 64, "a" * 64),
        _call("AUDIT_HEAD"),
        _call("AUDIT_SELECT"),
        _call("TRADING_SELECT"),
        _call("TRADING_UPDATE", "DEMO", "f", "HALT", "testing", "a@example.com", ts),
        _call("TRADING_SELECT"),
        _call("LEDGER_OPEN", "test", "100.0000", "USD", ts),
        _call("LEDGER_CURRENT"),
    ]) + "ROLLBACK;\n"
    out = db.run_script(script)
    assert "{admin,viewer}" in out  # roles aggregated in name order
    assert "DEMO\tf\tHALT\ttesting" in out
    assert db.query("SELECT count(*) FROM users") == [["0"]]  # rolled back


def test_database_refuses_live_through_the_store_statement(db: Psql) -> None:
    script = "BEGIN;\n" + _call("TRADING_UPDATE", "LIVE", "f", "OFF", "x", "me",
                                "2026-12-14T12:00:00Z") + "ROLLBACK;\n"
    with pytest.raises(MigrationError, match="trading_state_mode_check"):
        db.run_script(script)


def test_ledger_statements(db: Psql) -> None:
    ledger = db.query("INSERT INTO ledgers (name, opening_capital) VALUES ('t', 100) RETURNING id")[0][0]
    ts = "2026-12-14T12:00:00Z"
    script = "BEGIN;\n" + "".join([
        _call("LEDGER_INSERT", ledger, "BROKER", "TRADE_PNL", "-0.6000", "USD", ts, "mt5-sync",
              1001, 1000, 7001, "none", 0)
        .replace("$11, $12", "nullif($11, 'none'), nullif($12::bigint, 0)"),
        _call("LEDGER_ENTRIES", ledger),
    ]) + "ROLLBACK;\n"
    out = db.run_script(script)
    assert "BROKER\tTRADE_PNL\t-0.6000" in out
