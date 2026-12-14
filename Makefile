.PHONY: install lint typecheck test test-unit test-db migrate check

install:
	python -m pip install -e ".[dev]"

lint:
	ruff check src tests

typecheck:
	mypy

test-unit:
	pytest -m "not db and not api and not pgdriver"

test-db:
	pytest -m "db or pgdriver"

test:
	pytest

migrate:
	python -m carter.db.migrate --database-url "$$CARTER_DATABASE_URL"

check: lint typecheck test
