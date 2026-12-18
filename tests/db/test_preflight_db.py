from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from carter.db.migrate import DEFAULT_MIGRATIONS_DIR, Psql, migrate
from carter.ops.preflight import check_migrations

pytestmark = pytest.mark.db


def test_migration_check_passes_when_current_and_fails_when_pending(
        empty_db: Psql, tmp_path: Path) -> None:
    assert not check_migrations(empty_db).ok
    migrate(empty_db)
    result = check_migrations(empty_db)
    assert result.ok and "unchanged" in result.detail
    folder = tmp_path / "m"
    shutil.copytree(DEFAULT_MIGRATIONS_DIR, folder)
    n = len(list(folder.glob("*.sql"))) + 1
    (folder / f"{n:04d}_future.sql").write_text("SELECT 1;")
    assert "pending" in check_migrations(empty_db, folder).detail
