-- 0001: reference entities (who spends, on what, with which vendor).
-- Money invariant: every monetary column in this schema is NUMERIC(14,6) and named *_usd.

CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE organizations (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug          text NOT NULL UNIQUE CHECK (slug = lower(slug)),
    name          text NOT NULL,
    base_currency char(3) NOT NULL DEFAULT 'USD' CHECK (base_currency = 'USD'),
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE teams (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id             uuid NOT NULL REFERENCES organizations (id),
    name               text NOT NULL,
    -- System teams (e.g. UNALLOCATED) hold usage that cannot be attributed to a real team.
    is_system          boolean NOT NULL DEFAULT false,
    monthly_budget_usd numeric(14, 6) CHECK (monthly_budget_usd IS NULL OR monthly_budget_usd >= 0),
    created_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, name),
    UNIQUE (id, org_id)  -- target for composite FKs that must stay inside one org
);

CREATE TABLE engineers (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id         uuid NOT NULL REFERENCES organizations (id),
    team_id        uuid NOT NULL,
    email          text NOT NULL CHECK (email = lower(email)),
    github_login   text CHECK (github_login IS NULL OR github_login = lower(github_login)),
    display_name   text NOT NULL,
    started_on     date NOT NULL,
    ended_on       date CHECK (ended_on IS NULL OR ended_on >= started_on),
    -- Exactly one UNALLOCATED engineer per org: the explicit home for usage nobody owns.
    is_unallocated boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, email),
    UNIQUE (org_id, github_login),
    UNIQUE (id, org_id),
    FOREIGN KEY (team_id, org_id) REFERENCES teams (id, org_id)
);
CREATE UNIQUE INDEX engineers_one_unallocated_per_org ON engineers (org_id) WHERE is_unallocated;
CREATE INDEX engineers_team_idx ON engineers (team_id);

CREATE TABLE vendors (
    id                                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code                              text NOT NULL UNIQUE CHECK (code = lower(code)),
    display_name                      text NOT NULL,
    billing_model                     text NOT NULL
                                      CHECK (billing_model IN ('SEAT', 'SEAT_WITH_POOL', 'USAGE')),
    -- The vendor's own billing clock; ingestion converts to UTC fact_date. Invalid names raise.
    billing_timezone                  text NOT NULL
                                      CHECK (timezone(billing_timezone, TIMESTAMPTZ '2000-01-01') IS NOT NULL),
    -- Health/staleness thresholds (used by Milestone 2 health computation).
    expected_lag_hours                integer NOT NULL CHECK (expected_lag_hours >= 0),
    stale_after_hours                 integer NOT NULL CHECK (stale_after_hours > 0),
    failed_after_consecutive_failures integer NOT NULL CHECK (failed_after_consecutive_failures > 0),
    created_at                        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE models (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    vendor_id    uuid NOT NULL REFERENCES vendors (id),
    code         text NOT NULL,
    display_name text NOT NULL,
    -- SEAT: licence fee line; REQUEST: counted requests; TOKEN: metered tokens.
    model_kind   text NOT NULL CHECK (model_kind IN ('SEAT', 'REQUEST', 'TOKEN')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (vendor_id, code)
);
