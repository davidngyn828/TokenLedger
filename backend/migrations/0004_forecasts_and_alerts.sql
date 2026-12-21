-- 0004: forecasts, backtests, alerts.

-- One row per (run, scope, target_date, component). A run is a set of rows sharing run_id.
-- ORG scope uses org_id as scope_id so the uniqueness key needs no NULL handling.
CREATE TABLE forecasts (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id         uuid NOT NULL,
    org_id         uuid NOT NULL REFERENCES organizations (id),
    scope_type     text NOT NULL CHECK (scope_type IN ('ORG', 'TEAM', 'VENDOR')),
    scope_id       uuid NOT NULL,
    generated_at   timestamptz NOT NULL DEFAULT now(),
    as_of_date     date NOT NULL,  -- last fact_date used as history
    target_date    date NOT NULL,
    component      text NOT NULL CHECK (component IN ('SEAT_BASELINE', 'VARIABLE', 'TOTAL')),
    p10_usd        numeric(14, 6) NOT NULL,
    p50_usd        numeric(14, 6) NOT NULL,
    p90_usd        numeric(14, 6) NOT NULL,
    method_version text NOT NULL,
    CHECK (target_date > as_of_date),
    CHECK (p10_usd <= p50_usd AND p50_usd <= p90_usd),
    UNIQUE (run_id, scope_type, scope_id, target_date, component)
);
CREATE INDEX forecasts_scope_idx ON forecasts (org_id, scope_type, scope_id, generated_at DESC);

-- Walk-forward backtest summaries. Ratios are dimensionless NUMERIC, not money.
CREATE TABLE forecast_backtest_runs (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id             uuid NOT NULL REFERENCES organizations (id),
    scope_type         text NOT NULL CHECK (scope_type IN ('ORG', 'TEAM', 'VENDOR')),
    scope_id           uuid NOT NULL,
    method_version     text NOT NULL,
    run_at             timestamptz NOT NULL DEFAULT now(),
    history_start      date NOT NULL,
    history_end        date NOT NULL,
    initial_train_days integer NOT NULL CHECK (initial_train_days > 0),
    horizon_days       integer NOT NULL CHECK (horizon_days > 0),
    step_days          integer NOT NULL CHECK (step_days > 0),
    n_folds            integer NOT NULL CHECK (n_folds > 0),
    wape               numeric(10, 6) NOT NULL CHECK (wape >= 0),
    bias               numeric(10, 6) NOT NULL,
    nominal_coverage   numeric(10, 6) NOT NULL CHECK (nominal_coverage BETWEEN 0 AND 1),
    empirical_coverage numeric(10, 6) NOT NULL CHECK (empirical_coverage BETWEEN 0 AND 1),
    fold_metrics       jsonb NOT NULL DEFAULT '[]',
    params             jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX backtest_scope_idx ON forecast_backtest_runs (org_id, scope_type, scope_id, run_at DESC);

CREATE TABLE alerts (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id               uuid NOT NULL REFERENCES organizations (id),
    detector             text NOT NULL
                         CHECK (detector IN ('SPEND_SPIKE', 'BUDGET_RISK', 'POOL_EXHAUSTION', 'IDLE_SEATS')),
    severity             text NOT NULL CHECK (severity IN ('INFO', 'WARNING', 'CRITICAL')),
    status               text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED')),
    vendor_id            uuid REFERENCES vendors (id),
    team_id              uuid REFERENCES teams (id),
    engineer_id          uuid REFERENCES engineers (id),
    period_start         date NOT NULL,
    period_end           date NOT NULL,
    title                text NOT NULL,
    detail               jsonb NOT NULL DEFAULT '{}',
    estimated_impact_usd numeric(14, 6) CHECK (estimated_impact_usd IS NULL OR estimated_impact_usd >= 0),
    -- Deterministic key so re-running a detector updates the alert instead of duplicating it.
    dedupe_key           text NOT NULL,
    first_detected_at    timestamptz NOT NULL DEFAULT now(),
    last_detected_at     timestamptz NOT NULL DEFAULT now(),
    resolved_at          timestamptz,
    CHECK (period_end >= period_start),
    UNIQUE (org_id, dedupe_key)
);
CREATE INDEX alerts_open_idx ON alerts (org_id, status, last_detected_at DESC);
