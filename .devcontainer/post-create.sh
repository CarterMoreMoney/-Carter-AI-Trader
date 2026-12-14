#!/usr/bin/env bash
set -euo pipefail
sudo apt-get update -y
sudo apt-get install -y --no-install-recommends postgresql-client
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
echo "Carter dev environment ready. Run: make check"
