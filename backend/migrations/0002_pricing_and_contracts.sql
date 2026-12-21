-- 0002: versioned pricing and commercial terms.

CREATE TABLE model_pricing_versions (
    id                       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_id                 uuid NOT NULL REFERENCES models (id),
    effective_from           date NOT NULL,
    effective_to             date,  -- inclusive; NULL = open-ended
    pricing_unit             text NOT NULL
                             CHECK (pricing_unit IN ('PER_SEAT_MONTH', 'PER_REQUEST', 'PER_MTOK')),
    -- PER_SEAT_MONTH / PER_REQUEST use unit_price_usd; PER_MTOK uses the four token prices.
    unit_price_usd           numeric(14, 6) CHECK (unit_price_usd >= 0),
    input_per_mtok_usd       numeric(14, 6) CHECK (input_per_mtok_usd >= 0),
    output_per_mtok_usd      numeric(14, 6) CHECK (output_per_mtok_usd >= 0),
    cache_read_per_mtok_usd  numeric(14, 6) CHECK (cache_read_per_mtok_usd >= 0),
    cache_write_per_mtok_usd numeric(14, 6) CHECK (cache_write_per_mtok_usd >= 0),
    change_reason            text,
    created_at               timestamptz NOT NULL DEFAULT now(),
    valid_during             daterange GENERATED ALWAYS AS (daterange(effective_from, effective_to, '[]')) STORED,
    CHECK (effective_to IS NULL OR effective_to >= effective_from),
    CHECK (
        (pricing_unit = 'PER_MTOK'
            AND unit_price_usd IS NULL
            AND input_per_mtok_usd IS NOT NULL AND output_per_mtok_usd IS NOT NULL
            AND cache_read_per_mtok_usd IS NOT NULL AND cache_write_per_mtok_usd IS NOT NULL)
        OR
        (pricing_unit <> 'PER_MTOK'
            AND unit_price_usd IS NOT NULL
            AND input_per_mtok_usd IS NULL AND output_per_mtok_usd IS NULL
            AND cache_read_per_mtok_usd IS NULL AND cache_write_per_mtok_usd IS NULL)
    ),
    -- A model has exactly one price in force on any date: no overlaps, ever.
    CONSTRAINT pricing_no_overlap EXCLUDE USING gist (model_id WITH =, valid_during WITH &&)
);

CREATE TABLE contracts_and_pools (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id               uuid NOT NULL REFERENCES organizations (id),
    vendor_id            uuid NOT NULL REFERENCES vendors (id),
    name                 text NOT NULL,
    contract_type        text NOT NULL
                         CHECK (contract_type IN ('SEAT_LICENSE', 'SEAT_WITH_POOL', 'USAGE_PAYG')),
    starts_on            date NOT NULL,
    ends_on              date CHECK (ends_on IS NULL OR ends_on >= starts_on),
    seats_purchased      integer CHECK (seats_purchased IS NULL OR seats_purchased >= 0),
    -- Pool: included usage shared across seats, reset each cycle; overage billed beyond it.
    pool_units_per_seat  numeric(14, 6) CHECK (pool_units_per_seat IS NULL OR pool_units_per_seat >= 0),
    pool_unit            text CHECK (pool_unit IS NULL OR pool_unit IN ('REQUESTS')),
    pool_cycle           text CHECK (pool_cycle IS NULL OR pool_cycle IN ('CALENDAR_MONTH_UTC')),
    monthly_budget_usd   numeric(14, 6) CHECK (monthly_budget_usd IS NULL OR monthly_budget_usd >= 0),
    created_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, vendor_id, name),
    CHECK (
        (contract_type = 'SEAT_WITH_POOL')
        = (pool_units_per_seat IS NOT NULL AND pool_unit IS NOT NULL AND pool_cycle IS NOT NULL)
    ),
    CHECK (contract_type = 'USAGE_PAYG' OR seats_purchased IS NOT NULL)
);
