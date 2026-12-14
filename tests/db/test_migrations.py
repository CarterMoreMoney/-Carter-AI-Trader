from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from carter.db.migrate import DEFAULT_MIGRATIONS_DIR, MigrationError, Psql, discover, migrate

pytestmark = pytest.mark.db


def test_all_migrations_apply_and_rerun_is_a_no_op(empty_db: Psql) -> None:
    first = migrate(empty_db)
    assert [m.version for m in first] == [m.version for m in discover()]
    assert migrate(empty_db) == []
    rows = empty_db.query("SELECT version FROM schema_migrations ORDER BY version")
    assert [int(r[0]) for r in rows] == [m.version for m in discover()]


def test_edited_migration_is_refused(empty_db: Psql, tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    shutil.copytree(DEFAULT_MIGRATIONS_DIR, folder)
    migrate(empty_db, folder)
    target = folder / "0001_foundation.sql"
    target.write_text(target.read_text() + "\n-- sneaky edit\n")
    with pytest.raises(MigrationError, match="edited after it was applied"):
        migrate(empty_db, folder)


def test_missing_migration_file_is_refused(empty_db: Psql, tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    shutil.copytree(DEFAULT_MIGRATIONS_DIR, folder)
    migrate(empty_db, folder)
    last = sorted(folder.glob("*.sql"))[-1]
    last.unlink()
    with pytest.raises(MigrationError, match="file is missing"):
        migrate(empty_db, folder)


def test_failed_migration_leaves_no_trace(empty_db: Psql, tmp_path: Path) -> None:
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_broken.sql").write_text(
        "CREATE TABLE half_done (id int);\nSELECT this_function_does_not_exist();\n"
    )
    with pytest.raises(MigrationError):
        migrate(empty_db, folder)
    assert empty_db.query("SELECT to_regclass('public.half_done') IS NULL") == [["t"]]
    assert empty_db.query("SELECT count(*) FROM schema_migrations") == [["0"]]


def test_gaps_in_numbering_are_refused(tmp_path: Path) -> None:
    (tmp_path / "0001_a.sql").write_text("SELECT 1;")
    (tmp_path / "0003_c.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="without gaps"):
        discover(tmp_path)
