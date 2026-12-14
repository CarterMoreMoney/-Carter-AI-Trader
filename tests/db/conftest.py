from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from carter.db.migrate import MigrationError, Psql, migrate


def _url() -> str:
    url = os.environ.get("CARTER_TEST_DATABASE_URL")
    if not url:
        pytest.fail(
            "CARTER_TEST_DATABASE_URL is not set. Database tests are required, not optional: "
            "run them in Codespaces or CI, or deselect them explicitly with -m 'not db'."
        )
    return url


@pytest.fixture
def empty_db() -> Iterator[Psql]:
    """A database with an empty public schema (destroys the test database's contents)."""
    db = Psql(_url())
    db.query("DROP SCHEMA public CASCADE")
    db.query("CREATE SCHEMA public")
    yield db


@pytest.fixture
def db(empty_db: Psql) -> Psql:
    """A database with every migration applied."""
    migrate(empty_db)
    return empty_db


class SqlRefused(AssertionError):
    pass


def expect_refused(db: Psql, sql: str, match: str) -> None:
    try:
        db.query(sql)
    except MigrationError as exc:
        assert match in str(exc), f"refused, but for another reason: {exc}"
        return
    raise SqlRefused(f"statement was accepted but should have been refused: {sql}")
