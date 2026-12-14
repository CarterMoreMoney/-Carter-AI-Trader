import pytest

from carter.db.migrate import MigrationError, libpq_env


def test_url_becomes_libpq_environment() -> None:
    env = libpq_env("postgresql://carter:p%40ss@db.example:5433/carter?sslmode=require")
    assert env == {
        "PGHOST": "db.example",
        "PGPORT": "5433",
        "PGUSER": "carter",
        "PGPASSWORD": "p@ss",
        "PGDATABASE": "carter",
        "PGSSLMODE": "require",
    }


def test_socket_host_in_query() -> None:
    assert libpq_env("postgresql://u@localhost/db?host=/tmp")["PGHOST"] == "/tmp"


@pytest.mark.parametrize("url", ["mysql://x/y", "postgresql://u@h/db?evil=1"])
def test_bad_urls_are_refused(url: str) -> None:
    with pytest.raises(MigrationError):
        libpq_env(url)
