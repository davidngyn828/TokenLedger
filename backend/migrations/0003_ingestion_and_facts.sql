-- 0003: ingestion bookkeeping and the single normalized fact table.

CREATE TABLE sync_runs (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id           uuid NOT NULL REFERENCES organizations (id),
    vendor_id        uuid NOT NULL REFERENCES vendors (id),
    trigger          text NOT NULL DEFAULT 'SCHEDULED' CHECK (trigger IN ('SCHEDULED', 'BACKFILL', 'MANUAL')),
    status           text NOT NULL CHECK (status IN ('RUNNING', 'SUCCEEDED', 'PARTIAL', 'FAILED')),
    window_start     date NOT NULL,  -- UTC fact_date range this run attempted to cover
    window_end       date NOT NULL,
    started_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    pages_fetched    integer NOT NULL DEFAULT 0,
    pages_failed     integer NOT NULL DEFAULT 0,
    records_fetched  integer NOT NULL DEFAULT 0,
    records_upserted integer NOT NULL DEFAULT 0,
    rate_limit_hits  integer NOT NULL DEFAULT 0,
    retries          integer NOT NULL DEFAULT 0,
    -- Latest instant for which the vendor's data is known complete. Staleness is measured from this.
    vendor_watermark timestamptz,
    error_message    text,
    error_detail     jsonb,
    CHECK (window_end >= window_start),
    CHECK (status = 'RUNNING' OR finished_at IS NOT NULL)
);
CREATE INDEX sync_runs_vendor_started_idx ON sync_runs (vendor_id, started_at DESC);

-- The one table every customer-facing metric reads from.
CREATE TABLE daily_spend_facts (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id             uuid NOT NULL REFERENCES organizations (id),
    fact_date          date NOT NULL,  -- UTC calendar date
    vendor_id          uuid NOT NULL REFERENCES vendors (id),
    model_id           uuid NOT NULL REFERENCES models (id),
    team_id            uuid NOT NULL,
    engineer_id        uuid NOT NULL,  -- never NULL: unattributed usage -> the UNALLOCATED engineer
    contract_id        uuid REFERENCES contracts_and_pools (id),
    pricing_version_id uuid REFERENCES model_pricing_versions (id),
    cost_category      text NOT NULL CHECK (cost_category IN ('SEAT_FEE', 'USAGE', 'POOL_OVERAGE')),
    cost_usd           numeric(14, 6) NOT NULL CHECK (cost_usd >= 0),
    seat_days          numeric(10, 6) NOT NULL DEFAULT 0 CHECK (seat_days >= 0),
    -- Vendor-reported interactions (requests, suggestions + chat turns). Idle seat = seat_days>0, activity 0.
    activity_count     bigint NOT NULL DEFAULT 0 CHECK (activity_count >= 0),
    input_tokens       bigint NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens      bigint NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    cache_read_tokens  bigint NOT NULL DEFAULT 0 CHECK (cache_read_tokens >= 0),
    cache_write_tokens bigint NOT NULL DEFAULT 0 CHECK (cache_write_tokens >= 0),
    attribution_status text NOT NULL DEFAULT 'ATTRIBUTED' CHECK (attribution_status IN ('ATTRIBUTED', 'UNALLOCATED')),
    raw_identities     text[] NOT NULL DEFAULT '{}',  -- vendor-side identities folded into an UNALLOCATED row
    sync_run_id        uuid REFERENCES sync_runs (id),
    ingested_at        timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (engineer_id, org_id) REFERENCES engineers (id, org_id),
    FOREIGN KEY (team_id, org_id) REFERENCES teams (id, org_id),
    -- Idempotency anchor: re-ingesting a window upserts onto this grain, never duplicates.
    CONSTRAINT daily_spend_facts_grain UNIQUE (org_id, fact_date, vendor_id, model_id, engineer_id, cost_category),
    CHECK ((cost_category = 'SEAT_FEE') = (seat_days > 0))
);
CREATE INDEX dsf_org_date_idx      ON daily_spend_facts (org_id, fact_date);
CREATE INDEX dsf_team_date_idx     ON daily_spend_facts (team_id, fact_date);
CREATE INDEX dsf_vendor_date_idx   ON daily_spend_facts (vendor_id, fact_date);
CREATE INDEX dsf_engineer_date_idx ON daily_spend_facts (engineer_id, fact_date);

-- Attribution integrity: a fact is UNALLOCATED if and only if it points at the UNALLOCATED engineer.
CREATE FUNCTION daily_spend_facts_check_attribution() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_is_unallocated boolean;
BEGIN
    IF NEW.engineer_id IS NULL THEN
        RETURN NEW;  -- let the NOT NULL constraint report this, with its own clear message
    END IF;
    SELECT is_unallocated INTO v_is_unallocated FROM engineers WHERE id = NEW.engineer_id;
    IF v_is_unallocated IS DISTINCT FROM (NEW.attribution_status = 'UNALLOCATED') THEN
        RAISE EXCEPTION 'attribution_status % does not match engineer % (is_unallocated=%)',
            NEW.attribution_status, NEW.engineer_id, v_is_unallocated
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER daily_spend_facts_attribution
    BEFORE INSERT OR UPDATE ON daily_spend_facts
    FOR EACH ROW EXECUTE FUNCTION daily_spend_facts_check_attribution();
