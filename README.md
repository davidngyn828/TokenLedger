# TokenLedger

FinOps and spend intelligence for multi-vendor AI coding spend (Copilot, Cursor, Claude Code).
Full architecture write-up lands with Milestone 5; this is the quickstart (Milestones 1-3).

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
make forecast    # 12-month forecast (org, vendors, teams) -> `forecasts`
make backtest    # walk-forward backtest -> `forecast_backtest_runs`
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

## Forecasting (Milestone 3)
`app/forecasting/` forecasts **12 full calendar months** per scope (org, each vendor, each team) as
daily and monthly p10/p50/p90 for three components: `SEAT_BASELINE`, `VARIABLE`, `TOTAL`.

* **Seat baseline** = current seats x seat price in force at the forecast origin / days in month,
  with seat-count uncertainty bootstrapped from the empirical weekly seat changes.
* **Variable** (usage + overage) = weekday factors x robust (Huber, statsmodels RLM) linear trend on the
  last 84 days. Spikes are winsorised before the fit, so a one-off runaway agent is not extrapolated
  for a year, but they are kept as *episodes* that future paths replay at a prior-shrunk observed rate
  (episodes / (days + 365)). The median ignores one-offs; the upper tail remembers the risk.
* **Intervals are empirical**: 500 simulated paths per scope (block-bootstrapped residuals, trend re-fit
  on each synthetic history). Monthly quantiles come from monthly sums of the same paths: they are
  not sums of daily quantiles. Runs are seeded and reproducible.
* Floats exist only inside the model; facts are read as Decimal and forecasts are stored as `NUMERIC(14,6)`.
  Forecasts are estimates and are never part of reconciliation.

**Walk-forward backtest** (`make backtest`): expanding window, 84 training days, 7-day steps, horizons
of 28 and 56 days. Each fold sees only facts dated <= its origin and the seat prices in force then.
Stored per scope: WAPE, bias, empirical 80% coverage (daily), horizon-sum WAPE/coverage, and a
seasonal-naive benchmark. Latest results (synthetic data, one run, 6-10 overlapping folds, so read
them as indicative, not precise):

| scope | h | WAPE | naive | bias | 80% cov |
|---|---|---|---|---|---|
| org | 28 | 0.142 | 0.139 | -9% | 0.72 |
| org | 56 | 0.121 | 0.120 | -3% | 0.78 |
| claude_code | 28 | 0.170 | 0.167 | -10% | 0.75 |
| copilot | 28 | 0.009 | 0.019 | +0.3% | 1.00 |
| cursor | 28 | 0.080 | 0.100 | -8% | 0.86 |

Honest reading: daily spend is noisy (about 12-14% WAPE is close to the floor), and the model only
matches the seasonal-naive forecast there. Its added value is calibrated intervals and a 12-month
horizon. Known misses: events that cannot be foreseen (the Dec runaway under-forecasts Platform by
about 24-31%; the Nov Cursor pool exhaustion costs Cursor about 7-8%), and Mobile over-forecasts at
56 days (+13%) because its new hires ramp up and a linear trend overshoots. Coverage is slightly below
the nominal 80% at the org level. A level-anchored trend variant and shorter fit windows were tried
and rejected: they were worse in backtests.

## Synthetic data (`data/raw`)
`copilot/`, `cursor/`, `claude_code/` hold raw vendor-shaped JSONL (UTC, UTC epoch-ms, and
America/Los_Angeles clocks respectively). `truth_facts.jsonl` is the exact set of
`daily_spend_facts` rows a correct ingestion must produce; `truth_summary.json` lists the injected
anomalies (12 idle Copilot seats, Cursor pool exhaustion on 2026-11-20, runaway Opus engineer
Dec 1-6, Opus repricing on 2026-10-15). Rounding rule: sum exactly per fact grain, then round once to 6 dp.
