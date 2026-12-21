-- 0005: forecasts hold both daily points and monthly-sum points (the fan chart's unit).
-- Monthly quantiles are NOT sums of daily quantiles; they come from the same simulated paths.

ALTER TABLE forecasts
    ADD COLUMN granularity text NOT NULL DEFAULT 'DAY' CHECK (granularity IN ('DAY', 'MONTH'));

-- The original UNIQUE (run_id, scope_type, scope_id, target_date, component) was auto-named;
-- find it by its columns rather than guessing the (possibly truncated) name.
DO $$
DECLARE
    c text;
BEGIN
    SELECT conname INTO c FROM pg_constraint
    WHERE conrelid = 'forecasts'::regclass AND contype = 'u';
    EXECUTE format('ALTER TABLE forecasts DROP CONSTRAINT %I', c);
END $$;

ALTER TABLE forecasts ADD CONSTRAINT forecasts_point_uq
    UNIQUE (run_id, scope_type, scope_id, granularity, target_date, component);

-- MONTH rows use target_date = first day of the month.
ALTER TABLE forecasts ADD CONSTRAINT forecasts_month_start
    CHECK (granularity = 'DAY' OR target_date = date_trunc('month', target_date)::date);
