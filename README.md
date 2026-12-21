# TokenLedger

FinOps and spend intelligence for multi-vendor AI coding spend (Copilot, Cursor, Claude Code).
Architecture write-up below the quickstart.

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
make web-install && make web       # dashboard on :3000 (or: docker compose up -d --build frontend)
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

## Dashboard (Milestone 5)
Next.js 15 (App Router) + Tailwind + Recharts in `frontend/`. One page, five components, each backed by exactly one API call:

| component | source | what it is for |
|---|---|---|
| Health Banner (sticky) | `/health/vendors` | HEALTHY / DEGRADED / STALE / FAILED per vendor with lag vs expectation. If the API itself is unreachable the banner says `FAILED`, never silence |
| 12-Month Forecast Fan Chart | `/forecast` | actual months (partial months drawn lighter) then P10-P90 band and P50 line; Total / Usage / Seats toggle; the walk-forward backtest (WAPE vs seasonal-naive, band coverage) is printed under the chart |
| Anomaly & Waste Feed | `/alerts` | ranked alerts with evidence and Acknowledge; Active / Resolved / All |
| Reconciliation Badge | `/reconciliation` | green only if all six breakdowns equal the org total; click for the per-view table to 6 dp |
| Engineer Cost Guidance | `/engineers/{id}` | per-person rules with savings per 30 days and "show the numbers behind this" |

Frontend decisions worth knowing:
- **Money is never a JS number for display.** The API sends decimal strings; `lib/money.ts` converts to integer
  micro-dollars (`BigInt`), rounds half away from zero and formats from that (unit-tested). The only float conversion
  is chart geometry.
- **No CORS.** The browser talks only to Next; `next.config.mjs` rewrites `/api/*` to `API_URL` (FastAPI).
- **Status is never colour alone** (icon + word), and failures are loud: an API error renders an error box with Retry.
- `make web` (dev, :3000) or `docker compose up -d --build frontend`. `make test` also runs the frontend unit tests.

## Architecture decisions
**One fact table, many views.** Everything customer-facing is a `GROUP BY` over `daily_spend_facts`
(grain: org, day, vendor, model, engineer, cost category). Because there is no second store, "does the team view
equal the vendor view" is a property of SQL, and `/reconciliation` proves it at runtime with six independent
breakdowns at a $0.000001 tolerance. Totals that disagree are shown as a red badge, not hidden.

**Exact money.** `NUMERIC(14,6)` in Postgres, `Decimal` in Python, strings on the wire, `BigInt` in the browser.
Fact rows are summed exactly and rounded once. Floats appear only inside the forecasting model, and its outputs are
quantised to 6 dp on the way into the database.

**`UNALLOCATED` is a real engineer.** Unmapped identities (contractor logins, departed users, CI keys) are attributed to a
system engineer/team, enforced by an FK plus a trigger. Spend therefore cannot silently fall out of the totals, and the
dashboard shows it as its own row.

**Ingestion you can re-run.** The fact grain is unique and each synced day is replaced atomically (delete + insert in one
transaction), so retrying or overlapping windows cannot double count. A day is committed only if it is provably complete:
if pagination breaks mid-day, the watermark stops at the last fully received UTC day. Vendor clocks (UTC, epoch-ms,
America/Los_Angeles with DST) are converted to UTC before bucketing. Chaos (429s, transient and permanent 500s, outages,
duplicate rows) is part of the mock vendors and the tests.

**Honest health.** Lag is measured from the vendor's own watermark (`data_through`), not from when we last ran.
FAILED > STALE > DEGRADED > HEALTHY. `data_freshness` is attached to every response, including errors.

**Forecasting that admits its error.** Seat cost is deterministic; usage is a robust (Huber) weekday-adjusted trend plus
replayed spike "episodes" at a shrunk rate, with a block-bootstrap giving empirical P10/P50/P90. A walk-forward backtest
is stored and displayed next to the forecast. Current result: WAPE 14.2% / 12.1% at 28/56 days versus 13.9% / 12.0% for
seasonal-naive, i.e. **it does not beat the naive baseline on this dataset**, and the 28-day 80% band covers 73%. The UI
says so rather than hiding it; the value of the model is the band and the seat/usage decomposition, not point accuracy.

**Detectors are pure reads; alerts are state.** Each detector returns candidates; a store upserts them by a stable
`dedupe_key` with an open / acknowledged / resolved machine, so a human decision survives re-runs.

**Guidance is rules, not an LLM.** Every suggestion is reproducible, cites its evidence, and its savings are computed
in `Decimal` from the prices in force. Spike days are carved out of the baseline so one incident is not counted twice.

**What I would do next / known limits.** The data is synthetic; real vendor schemas will need adapter work. Pricing is
versioned but the dashboard has no UI to edit it. Forecast intervals are optimistic at short horizons (see above). There
is no auth or multi-tenant UI (the schema is org-scoped; the API serves one configured org).

## Synthetic data (`data/raw`)
`copilot/`, `cursor/`, `claude_code/` hold raw vendor-shaped JSONL (UTC, UTC epoch-ms, and
America/Los_Angeles clocks respectively). `truth_facts.jsonl` is the exact set of
`daily_spend_facts` rows a correct ingestion must produce; `truth_summary.json` lists the injected
anomalies (12 idle Copilot seats, Cursor pool exhaustion on 2026-11-20, runaway Opus engineer
Dec 1-6, Opus repricing on 2026-10-15). Rounding rule: sum exactly per fact grain, then round once to 6 dp.
