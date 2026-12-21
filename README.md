# TokenLedger

FinOps and spend intelligence for multi-vendor AI coding spend (Copilot, Cursor, Claude Code).
Full architecture write-up lands with Milestone 5; this is the quickstart (Milestones 1-2).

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
docker compose up -d --build mock-vendors   # vendor chaos mock on :9000 (MOCK_CHAOS=none|default)
make ingest      # sync all vendors through the mock; prints pages / 429s / retries / committed range
docker compose up --build api   # API on :8000, GET /healthz
```

## Ingestion (Milestone 2)
`app/vendors/mock_server.py` serves the raw files with counter-based chaos: 429 + `Retry-After`,
transient and permanent 500 pages, outages, duplicate rows on page seams, and per-vendor reporting
lag (Copilot 48h, Cursor 24h, Claude Code 12h) with an honest `data_through` watermark.
`app/vendors/client.py` honours `Retry-After`, backs off on 5xx, and never treats a broken pull as
complete. `app/ingestion.py` writes **only days it can prove complete** and atomically replaces
that vendor's facts for them, so re-running any window is safe and a partial pull can never
overwrite a good day. `app/normalize.py` converts vendor clocks to the UTC `fact_date` (Los Angeles
buckets via their offset, DST included) and prices from `model_pricing_versions`.
`app/health.py` derives HEALTHY / DEGRADED / STALE / FAILED from `sync_runs`; lag is measured from the
vendor watermark. `app/reconciliation.py` proves every breakdown sums to the org total.

## Synthetic data (`data/raw`)
`copilot/`, `cursor/`, `claude_code/` hold raw vendor-shaped JSONL (UTC, UTC epoch-ms, and
America/Los_Angeles clocks respectively). `truth_facts.jsonl` is the exact set of
`daily_spend_facts` rows a correct ingestion must produce; `truth_summary.json` lists the injected
anomalies (12 idle Copilot seats, Cursor pool exhaustion on 2026-11-20, runaway Opus engineer
Dec 1-6, Opus repricing on 2026-10-15). Rounding rule: sum exactly per fact grain, then round once to 6 dp.
