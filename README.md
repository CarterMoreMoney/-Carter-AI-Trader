# Carter AI Trader

A rules-first automated Forex trading system for Deriv MetaTrader 5, built in phases.
**It runs only in simulation or on an MT5 demo account. Real-money trading is disabled
in code and in the database.** No system can guarantee trading profits, and this one
does not try to.

## Status: Phase 1, Foundations

| Area | Where |
| --- | --- |
| Safe settings (SIMULATION default, LIVE locked in code) | `src/carter/config.py` |
| Database schema and checksum-verified migrations | `migrations/`, `src/carter/db/migrate.py` |
| Hash-chained, append-only audit log | `src/carter/audit/log.py` |
| Sign-in with 2FA, sessions, roles | `src/carter/security/` |
| Trading mode and kill switch (LIVE and auto-trading refused) | `src/carter/trading_state.py` |
| Simulated MT5 broker and broker interface | `src/carter/broker/` |
| $100 virtual ledger with reconciliation | `src/carter/ledger/` |
| HTTP API (FastAPI) and development server | `src/carter/api/` |
| PostgreSQL storage | `src/carter/db/postgres.py` |

## Working from an iPad

1. On github.com, open this repository → **Code** → **Codespaces** → **Create codespace on main**.
2. Wait for setup to finish (it installs Python packages and starts a private PostgreSQL).
3. In the terminal:

   ```
   make migrate     # create the database tables
   make check       # lint, type check and every test
   ```

4. Try the API: `python -m carter.api.devserver`, then open the forwarded port 8000 and add
   `/docs`. The terminal shows an admin email, password and 2FA secret for your
   authenticator app. Everything is in memory and disappears on restart.

Stop the codespace when you finish (GitHub Free includes 120 core-hours a month).

## Tests

| Command | What runs |
| --- | --- |
| `make test` | everything (needs PostgreSQL; provided in Codespaces and CI) |
| `make test-unit` | tests that need no database |
| `make test-db` | database tests |

GitHub Actions runs lint, strict type checking and every test on each push, and fails if
any test is skipped.

## Safety rules that code enforces

- `LIVE_TRADING_SUPPORTED = False` in `config.py`; any LIVE setting is refused at start-up.
- The database rejects `mode = 'LIVE'` and `autotrade_enabled = true`.
- Orders without a stop-loss are refused before they reach a broker.
- Audit log and ledger rows can never be updated or deleted.
- Secrets never live in the repository (`.env` is git-ignored; `.env.example` lists names only).
