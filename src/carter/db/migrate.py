"""Checksum-verified SQL migration runner.

Migrations are files named ``NNNN_description.sql`` in the ``migrations`` folder.
Each one is applied exactly once, inside a single transaction, together with a
row in ``schema_migrations`` that records its SHA-256 checksum. If an applied
file is later edited, or an applied migration's file disappears, the runner
refuses to continue, so the schema history cannot be silently rewritten.

The runner drives the standard ``psql`` client, so it works anywhere PostgreSQL
client tools are installed (Codespaces, CI and the Windows VPS) without a Python
database driver.

Usage::

    python -m carter.db.migrate --database-url postgresql://...
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
_NAME = re.compile(r"^(?P<version>\d{4})_(?P<name>[a-z0-9_]+)\.sql$")

_BOOTSTRAP = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    integer PRIMARY KEY,
    name       text NOT NULL,
    checksum   char(64) NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""


class MigrationError(RuntimeError):
    """The database and the migration files disagree, or a migration failed."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    checksum: str


def discover(directory: Path = DEFAULT_MIGRATIONS_DIR) -> list[Migration]:
    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = _NAME.match(path.name)
        if match is None:
            raise MigrationError(f"badly named migration file: {path.name}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        migrations.append(
            Migration(int(match["version"]), match["name"], path, digest)
        )
    versions = [m.version for m in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migration numbers must run 1, 2, 3... without gaps: {versions}")
    return migrations


_QUERY_TO_ENV = {
    "host": "PGHOST",
    "port": "PGPORT",
    "user": "PGUSER",
    "password": "PGPASSWORD",
    "dbname": "PGDATABASE",
    "sslmode": "PGSSLMODE",
    "sslrootcert": "PGSSLROOTCERT",
    "application_name": "PGAPPNAME",
}


def libpq_env(database_url: str) -> dict[str, str]:
    """Translate a ``postgresql://`` URL into libpq environment variables."""
    parts = urlsplit(database_url)
    if parts.scheme not in ("postgres", "postgresql"):
        raise MigrationError("database URL must start with postgresql://")
    env: dict[str, str] = {}
    if parts.hostname:
        env["PGHOST"] = parts.hostname
    if parts.port:
        env["PGPORT"] = str(parts.port)
    if parts.username:
        env["PGUSER"] = unquote(parts.username)
    if parts.password:
        env["PGPASSWORD"] = unquote(parts.password)
    if parts.path.strip("/"):
        env["PGDATABASE"] = unquote(parts.path.strip("/"))
    for key, values in parse_qs(parts.query).items():
        target = _QUERY_TO_ENV.get(key)
        if target is None:
            raise MigrationError(f"unsupported database URL option: {key}")
        env[target] = values[-1]
    return env


class Psql:
    """Minimal wrapper around the psql command-line client."""

    def __init__(self, database_url: str, psql_path: str = "psql") -> None:
        self._url = database_url
        self._psql = psql_path

    def _run(self, args: list[str], stdin: str | None = None) -> str:
        cmd = [self._psql, "--no-psqlrc", "-X", "-q", "-v", "ON_ERROR_STOP=1", *args]
        # Connection details go through libpq environment variables, not the
        # command line, so the password never appears in process listings.
        env = {**os.environ, **libpq_env(self._url)}
        proc = subprocess.run(  # noqa: S603 - fixed executable, no shell
            cmd,
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            raise MigrationError(proc.stderr.strip() or f"psql exited with {proc.returncode}")
        return proc.stdout

    def execute_file(self, path: Path) -> None:
        self._run(["--single-transaction", "-f", str(path)])

    def run_script(self, script: str) -> str:
        """Run a psql script from standard input and return its unaligned output."""
        return self._run(["-A", "-t", "-F", "\t"], stdin=script)

    def query(self, sql: str) -> list[list[str]]:
        out = self._run(["-A", "-t", "-F", "\t", "-c", sql])
        return [line.split("\t") for line in out.splitlines() if line]


def applied_migrations(db: Psql) -> dict[int, tuple[str, str]]:
    db.query(_BOOTSTRAP)
    rows = db.query("SELECT version, name, checksum FROM schema_migrations ORDER BY version")
    return {int(v): (n, c.strip()) for v, n, c in rows}


def migrate(db: Psql, directory: Path = DEFAULT_MIGRATIONS_DIR) -> list[Migration]:
    """Apply pending migrations; return the ones applied in this run."""
    files = discover(directory)
    by_version = {m.version: m for m in files}
    applied = applied_migrations(db)

    for version, (name, checksum) in applied.items():
        migration = by_version.get(version)
        if migration is None:
            raise MigrationError(f"migration {version:04d}_{name} is applied but its file is missing")
        if migration.checksum != checksum:
            raise MigrationError(
                f"migration {migration.path.name} was edited after it was applied "
                f"(checksum {checksum[:12]}... recorded, {migration.checksum[:12]}... on disk)"
            )

    done: list[Migration] = []
    for migration in files:
        if migration.version in applied:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "apply.sql"
            script.write_text(
                migration.path.read_text(encoding="utf-8")
                + "\n-- recorded by carter.db.migrate\n"
                + "INSERT INTO schema_migrations (version, name, checksum) VALUES "
                + f"({migration.version}, '{migration.name}', '{migration.checksum}');\n",
                encoding="utf-8",
            )
            db.execute_file(script)
        done.append(migration)
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply Carter database migrations")
    parser.add_argument("--database-url", default=os.environ.get("CARTER_DATABASE_URL"))
    parser.add_argument("--migrations", type=Path, default=DEFAULT_MIGRATIONS_DIR)
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or CARTER_DATABASE_URL is required")
    try:
        applied = migrate(Psql(args.database_url), args.migrations)
    except MigrationError as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1
    if applied:
        for m in applied:
            print(f"applied {m.path.name}")
    else:
        print("database is up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
