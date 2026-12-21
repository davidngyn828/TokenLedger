# TokenLedger

FinOps and spend intelligence for multi-vendor AI coding spend (Copilot, Cursor, Claude Code).
Full architecture write-up lands with Milestone 5; this is the quickstart (Milestones 1-4).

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
make alerts      # run the four detectors -> `alerts` (idempotent)
docker compose up -d --build api   # API on :8000, docs at /docs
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

## Detectors, guidance and API (Milestone 4)
**Detectors** (`app/detectors/`, `make alerts`) read only `daily_spend_facts` and write `alerts` idempotently
(keyed by `dedupe_key`; a human `ACKNOWLEDGED` is never overwritten; alerts that stop firing auto-resolve and
reopen if they return):

| detector | fires when | on the synthetic data |
|---|---|---|
| `SPEND_SPIKE` | an engineer's daily variable spend exceeds their own 28-active-day median + max(5 robust sigma, 2x, $25) | the runaway Opus engineer, Dec 1-7, ~$3.9k; no false positives |
| `BUDGET_RISK` | MTD, or MTD + 14-day run-rate x days left, reaches 90% / 100% of a vendor-contract or team budget | Claude Code and Platform breached, Product projected over |
| `POOL_EXHAUSTION` | a shared request pool is exhausted, or the run-rate says it will be | Nov 20 exhaustion ($268.28 overage); Dec flagged at risk |
| `IDLE_SEATS` | a paid seat has had no vendor activity for 30+ days | 12 Copilot seats + a departed user's Cursor seat on `UNALLOCATED` |

**Guidance** (`app/guidance.py`) is a deterministic rule engine, not an LLM: `IDLE_SEAT`, `SPIKE_RECENT`,
`OPUS_HEAVY`, `POOL_OVERAGE`, `LOW_SEAT_USE`, `LOW_CACHE_REUSE`, `TOP_SPENDER`. Each suggestion carries its
evidence and an estimated saving per 30 days computed in Decimal from the prices in force. Spike days are
carved out of the normal-usage profile so savings are never double counted.

**API** (FastAPI, docs at `/docs`). Every response, including 404/422/500, is `{data | error, data_freshness}`;
if even freshness cannot be computed the API says `FAILED` rather than omit it. Money is an exact decimal string.

| endpoint | what it returns |
|---|---|
| `GET /overview?start&end&top` | window total vs previous window, by vendor, by team (incl. `UNALLOCATED`), daily, top engineers, budgets, `breakdowns_reconcile` |
| `GET /forecast?scope_type&scope_id&granularity` | latest run: p10/p50/p90 per component, actual monthly history, backtest WAPE/coverage and the naive benchmark |
| `GET /alerts?status&detector&limit` | ranked feed (default: open + acknowledged) with impact totals; `POST /alerts/{id}/acknowledge` |
| `GET /engineers/{id}` | 30-day spend by model and day, ranked guidance with savings, the engineer's alerts |
| `GET /health/vendors` | HEALTHY/DEGRADED/STALE/FAILED per vendor, lag, and recent sync runs |
| `GET /reconciliation?start&end` | six independent breakdowns vs the org total, max difference, `ok` at $0.000001 |

Tests check the API against the generator's ground truth: `/overview`, `/reconciliation` and the sum of all
61 `/engineers/{id}` totals agree to the micro-dollar.

## Synthetic data (`data/raw`)
`copilot/`, `cursor/`, `claude_code/` hold raw vendor-shaped JSONL (UTC, UTC epoch-ms, and
America/Los_Angeles clocks respectively). `truth_facts.jsonl` is the exact set of
`daily_spend_facts` rows a correct ingestion must produce; `truth_summary.json` lists the injected
anomalies (12 idle Copilot seats, Cursor pool exhaustion on 2026-11-20, runaway Opus engineer
Dec 1-6, Opus repricing on 2026-10-15). Rounding rule: sum exactly per fact grain, then round once to 6 dp.
