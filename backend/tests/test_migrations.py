"""Schema-level invariants: money is NUMERIC(14,6), no floats, grain/overlap/attribution enforced."""

import uuid
from datetime import date

import psycopg
import pytest
from sqlalchemy import Engine, text

from app.migrate import MIGRATIONS_DIR, MigrationError, apply_migrations
from app.seed import seed_reference_data

EXPECTED_TABLES = {
    "organizations", "teams", "engineers", "vendors", "models", "model_pricing_versions",
    "contracts_and_pools", "sync_runs", "daily_spend_facts", "forecasts", "forecast_backtest_runs",
    "alerts",
}


def test_all_tables_exist(engine: Engine):
    with engine.connect() as c:
        got = {r[0] for r in c.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"))}
    assert EXPECTED_TABLES <= got


def test_migrations_are_idempotent_and_checksummed(db_url: str):
    assert apply_migrations(db_url) == []  # second run applies nothing


def test_modified_applied_migration_is_rejected(db_url: str, tmp_path):
    for p in MIGRATIONS_DIR.glob("*.sql"):
        (tmp_path / p.name).write_text(p.read_text())
    (tmp_path / "0001_reference_entities.sql").write_text("-- tampered\n")
    with pytest.raises(MigrationError):
        apply_migrations(db_url, tmp_path)


def test_no_float_columns_anywhere(engine: Engine):
    with engine.connect() as c:
        bad = c.execute(text("""
            SELECT table_name, column_name, data_type FROM information_schema.columns
            WHERE table_schema = 'public'
              AND data_type IN ('real', 'double precision', 'money')
        """)).all()
    assert bad == [], f"float/money columns are forbidden: {bad}"


def test_every_usd_column_is_numeric_14_6(engine: Engine):
    with engine.connect() as c:
        cols = c.execute(text("""
            SELECT table_name, column_name, data_type, numeric_precision, numeric_scale
            FROM information_schema.columns
            WHERE table_schema = 'public' AND column_name LIKE '%\\_usd' ESCAPE '\\'
        """)).all()
    assert len(cols) >= 10
    for table, col, dtype, prec, scale in cols:
        assert (dtype, prec, scale) == ("numeric", 14, 6), f"{table}.{col} is {dtype}({prec},{scale})"


# ---- behavioural constraints, on a seeded DB, inside a rolled-back transaction ----
@pytest.fixture
def seeded(engine: Engine):
    seed_reference_data(engine)
    with engine.connect() as c:
        ids = {
            "org": c.execute(text("SELECT id FROM organizations WHERE slug='acme'")).scalar_one(),
            "vendor": c.execute(text("SELECT id FROM vendors WHERE code='claude_code'")).scalar_one(),
            "model": c.execute(text("SELECT id FROM models WHERE code='claude-opus-5-5'")).scalar_one(),
            "unalloc": c.execute(text("SELECT id FROM engineers WHERE is_unallocated")).scalar_one(),
            "unalloc_team": c.execute(text("SELECT id FROM teams WHERE is_system")).scalar_one(),
            "real_eng": c.execute(text(
                "SELECT id FROM engineers WHERE NOT is_unallocated ORDER BY email LIMIT 1")).scalar_one(),
            "real_team": c.execute(text("SELECT id FROM teams WHERE NOT is_system LIMIT 1")).scalar_one(),
        }
    return ids


def _insert_fact(c, ids, *, engineer, team, status="ATTRIBUTED", cost="1.5", category="USAGE",
                 seat_days="0", fact_date=date(2026, 7, 1)):
    c.execute(text("""
        INSERT INTO daily_spend_facts (org_id, fact_date, vendor_id, model_id, team_id, engineer_id,
                                       cost_category, cost_usd, seat_days, attribution_status)
        VALUES (:org, :d, :vendor, :model, :team, :eng, :cat, :cost, :seat_days, :status)
    """), {"org": ids["org"], "d": fact_date, "vendor": ids["vendor"], "model": ids["model"],
           "team": team, "eng": engineer, "cat": category, "cost": cost, "seat_days": seat_days,
           "status": status})


def test_overlapping_price_versions_are_rejected(engine: Engine, seeded):
    with engine.connect() as c, pytest.raises(Exception, match="pricing_no_overlap"):
        c.execute(text("""
            INSERT INTO model_pricing_versions (model_id, effective_from, effective_to, pricing_unit,
                input_per_mtok_usd, output_per_mtok_usd, cache_read_per_mtok_usd, cache_write_per_mtok_usd)
            VALUES (:m, '2026-11-01', NULL, 'PER_MTOK', 1, 1, 1, 1)
        """), {"m": seeded["model"]})


def test_fact_grain_is_unique_so_reingest_cannot_duplicate(engine: Engine, seeded):
    with engine.connect() as c:
        _insert_fact(c, seeded, engineer=seeded["real_eng"], team=seeded["real_team"])
        with pytest.raises(Exception, match="daily_spend_facts_grain"):
            _insert_fact(c, seeded, engineer=seeded["real_eng"], team=seeded["real_team"])
        c.rollback()


def test_upsert_on_grain_is_idempotent(engine: Engine, seeded):
    with engine.connect() as c:
        for _ in range(3):
            c.execute(text("""
                INSERT INTO daily_spend_facts (org_id, fact_date, vendor_id, model_id, team_id, engineer_id,
                                               cost_category, cost_usd)
                VALUES (:org, '2026-07-02', :vendor, :model, :team, :eng, 'USAGE', 2.25)
                ON CONFLICT ON CONSTRAINT daily_spend_facts_grain
                DO UPDATE SET cost_usd = EXCLUDED.cost_usd, updated_at = now()
            """), {"org": seeded["org"], "vendor": seeded["vendor"], "model": seeded["model"],
                   "team": seeded["real_team"], "eng": seeded["real_eng"]})
        n, total = c.execute(text(
            "SELECT count(*), sum(cost_usd) FROM daily_spend_facts WHERE fact_date='2026-07-02'")).one()
        c.rollback()
    assert n == 1 and str(total) == "2.250000"


def test_cost_is_stored_to_exactly_six_decimals(engine: Engine, seeded):
    with engine.connect() as c:
        _insert_fact(c, seeded, engineer=seeded["real_eng"], team=seeded["real_team"], cost="0.1234565")
        got = c.execute(text("SELECT cost_usd::text FROM daily_spend_facts")).scalar_one()
        c.rollback()
    assert got == "0.123457"  # numeric rounds half away from zero at scale 6


def test_unallocated_attribution_is_enforced_both_ways(engine: Engine, seeded):
    with engine.connect() as c:
        with pytest.raises(Exception, match="attribution_status"):
            _insert_fact(c, seeded, engineer=seeded["real_eng"], team=seeded["real_team"],
                         status="UNALLOCATED")
        c.rollback()
        with pytest.raises(Exception, match="attribution_status"):
            _insert_fact(c, seeded, engineer=seeded["unalloc"], team=seeded["unalloc_team"],
                         status="ATTRIBUTED")
        c.rollback()
        _insert_fact(c, seeded, engineer=seeded["unalloc"], team=seeded["unalloc_team"],
                     status="UNALLOCATED")
        c.rollback()


def test_fact_requires_engineer_and_seat_days_match_category(engine: Engine, seeded):
    with engine.connect() as c:
        with pytest.raises(Exception, match="null value"):
            _insert_fact(c, seeded, engineer=None, team=seeded["real_team"])
        c.rollback()
        with pytest.raises(Exception, match="check"):
            _insert_fact(c, seeded, engineer=seeded["real_eng"], team=seeded["real_team"],
                         category="SEAT_FEE", seat_days="0")
        c.rollback()


def test_negative_cost_rejected(engine: Engine, seeded):
    with engine.connect() as c, pytest.raises(Exception, match="check"):
        _insert_fact(c, seeded, engineer=seeded["real_eng"], team=seeded["real_team"], cost="-0.01")


def test_only_one_unallocated_engineer_per_org(engine: Engine, seeded):
    with engine.connect() as c, pytest.raises(Exception, match="engineers_one_unallocated_per_org"):
        c.execute(text("""
            INSERT INTO engineers (org_id, team_id, email, display_name, started_on, is_unallocated)
            VALUES (:org, :team, :email, 'second', '2024-01-01', true)
        """), {"org": seeded["org"], "team": seeded["unalloc_team"],
               "email": f"{uuid.uuid4().hex}@x.invalid"})


def test_engineer_cannot_join_team_from_another_org(engine: Engine, seeded):
    with engine.connect() as c, pytest.raises(Exception, match="foreign key|violates"):
        other = c.execute(text(
            "INSERT INTO organizations (slug, name) VALUES ('other', 'Other') RETURNING id")).scalar_one()
        c.execute(text("""
            INSERT INTO engineers (org_id, team_id, email, display_name, started_on)
            VALUES (:org, :team, 'x@other.invalid', 'x', '2024-01-01')
        """), {"org": other, "team": seeded["real_team"]})


def test_invalid_vendor_timezone_rejected(engine: Engine, seeded):
    with engine.connect() as c, pytest.raises(Exception):
        c.execute(text("""
            INSERT INTO vendors (code, display_name, billing_model, billing_timezone, expected_lag_hours,
                                 stale_after_hours, failed_after_consecutive_failures)
            VALUES ('bad', 'Bad', 'USAGE', 'Mars/Olympus_Mons', 1, 1, 1)
        """))


def test_psycopg_is_v3():
    assert psycopg.__version__.startswith("3.")
