#!/usr/bin/env bash
# The complete Phase 1 verification, the same steps as CI, from a clean database.
# Run in Codespaces: bash scripts/verify_phase1.sh
set -euo pipefail
: "${CARTER_TEST_DATABASE_URL:?set CARTER_TEST_DATABASE_URL (Codespaces sets it for you)}"

echo "== 1. Driver check"
python -c "import psycopg, fastapi; print('psycopg', psycopg.__version__, '| fastapi', fastapi.__version__)"

echo "== 2. Migrations from a clean database (twice: second run must do nothing)"
python - <<'PY'
import os
from carter.db.migrate import Psql
db = Psql(os.environ["CARTER_TEST_DATABASE_URL"])
db.query("DROP SCHEMA public CASCADE"); db.query("CREATE SCHEMA public")
PY
python -m carter.db.migrate --database-url "$CARTER_TEST_DATABASE_URL"
python -m carter.db.migrate --database-url "$CARTER_TEST_DATABASE_URL"

echo "== 3. Ruff";            ruff check src tests
echo "== 4. mypy (strict)";   mypy
echo "== 5. Every test, nothing may be skipped"
pytest -ra -q -p no:cacheprovider | tee /tmp/carter-tests.txt
if grep -qiE "[0-9]+ skipped" /tmp/carter-tests.txt; then echo "FAIL: tests were skipped"; exit 1; fi
echo "== Phase 1 verification passed"
