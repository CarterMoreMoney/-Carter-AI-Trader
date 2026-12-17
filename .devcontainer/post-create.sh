#!/usr/bin/env bash
set -euo pipefail

# Disable a broken Yarn repository if present.
if [ -f /etc/apt/sources.list.d/yarn.list ]; then
  sudo mv /etc/apt/sources.list.d/yarn.list \
    /etc/apt/sources.list.d/yarn.list.disabled
fi

# Install prerequisites.
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl

# Add the official PostgreSQL package repository.
sudo install -d /usr/share/postgresql-common/pgdg

sudo curl --fail --silent --show-error \
  -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
  https://www.postgresql.org/media/keys/ACCC4CF8.asc

echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
  | sudo tee /etc/apt/sources.list.d/pgdg.list

# Install PostgreSQL server and PostgreSQL 17 client.
sudo apt-get update -y
sudo apt-get install -y postgresql-16 postgresql-client-17

sudo service postgresql start

# Create the restricted application account.
sudo runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c \
"DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'carter') THEN
    CREATE ROLE carter LOGIN PASSWORD 'carter-dev-only';
  ELSE
    ALTER ROLE carter WITH LOGIN PASSWORD 'carter-dev-only';
  END IF;
END \$\$;"

# Create a separate development-only superuser for database tests.
sudo runuser -u postgres -- psql -v ON_ERROR_STOP=1 -c \
"DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'carter_test_admin') THEN
    CREATE ROLE carter_test_admin LOGIN SUPERUSER PASSWORD 'carter-test-admin-dev-only';
  ELSE
    ALTER ROLE carter_test_admin WITH LOGIN SUPERUSER PASSWORD 'carter-test-admin-dev-only';
  END IF;
END \$\$;"

# Create and assign the development databases.
for db in carter_dev carter_test; do
  if ! sudo runuser -u postgres -- psql -tAc \
    "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1; then
    sudo runuser -u postgres -- createdb -O carter "$db"
  fi

  sudo runuser -u postgres -- psql -v ON_ERROR_STOP=1 \
    -c "ALTER DATABASE $db OWNER TO carter"
done

python -m pip install --upgrade pip
python -m pip install -e ".[dev]"

echo "Carter development environment setup complete."
