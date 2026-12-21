# TokenLedger

FinOps and spend intelligence for multi-vendor AI coding spend (Copilot, Cursor, Claude Code).
Full architecture write-up lands with Milestone 5; this is the Milestone 1 quickstart.

## Invariants
1. Money is `NUMERIC(14,6)` in Postgres and `Decimal` in Python. Never floats. Money columns end in `_usd`.
2. Every metric reads the single `daily_spend_facts` table. Unattributed usage goes to the explicit
   `UNALLOCATED` engineer (enforced by FK + trigger), never dropped.
3. Ingestion is idempotent (unique fact grain), timezone-aware, and reports honest health.
4. Every API response carries `data_freshness`.

## Quickstart
```bash
make venv        # python 3.12 venv + deps in backend/.venv
make up          # postgres 16 via docker compose
make migrate     # apply backend/migrations/*.sql (idempotent, checksummed)
make seed        # org, teams, engineers, vendors, models, price versions, contracts
make generate    # 180-day raw vendor data + ground truth -> data/raw (gitignored)
make test        # pytest (needs the db from `make up`; uses a throwaway database)
docker compose up --build api   # API on :8000, GET /healthz
```

## Synthetic data (`data/raw`)
`copilot/`, `cursor/`, `claude_code/` hold raw vendor-shaped JSONL (UTC, UTC epoch-ms, and
America/Los_Angeles clocks respectively). `truth_facts.jsonl` is the exact set of
`daily_spend_facts` rows a correct ingestion must produce; `truth_summary.json` lists the injected
anomalies (12 idle Copilot seats, Cursor pool exhaustion on 2026-11-20, runaway Opus engineer
Dec 1-6, Opus repricing on 2026-10-15). Rounding rule: sum exactly per fact grain, then round once to 6 dp.
