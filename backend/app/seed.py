"""Load reference data (org, teams, engineers, vendors, models, pricing, contracts) into Postgres.

Idempotent: every row has a deterministic UUID and is upserted. Facts are NOT seeded here;
Milestone 2 ingestion builds daily_spend_facts from the generated raw vendor data.
"""

import sys

from sqlalchemy import Engine, text

from app.config import get_settings
from app.db import make_engine
from app.synth import world as w

ORG_ID = w.uid("org", w.ORG_SLUG)


def seed_reference_data(engine: Engine) -> dict[str, int]:
    engineers = w.build_engineers()
    vendor_id = {v.code: w.uid("vendor", v.code) for v in w.VENDORS}
    model_id = {m.code: w.uid("model", m.code) for m in w.MODELS}
    team_id = {name: w.uid("team", w.ORG_SLUG, name) for name, _, _ in w.TEAMS}
    team_id[w.UNALLOCATED] = w.uid("team", w.ORG_SLUG, w.UNALLOCATED)

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO organizations (id, slug, name) VALUES (:id, :slug, :name)
                ON CONFLICT (id) DO UPDATE SET slug = EXCLUDED.slug, name = EXCLUDED.name
            """),
            {"id": ORG_ID, "slug": w.ORG_SLUG, "name": w.ORG_NAME},
        )

        team_rows = [
            {"id": team_id[n], "org_id": ORG_ID, "name": n, "is_system": False, "budget": b}
            for n, _, b in w.TEAMS
        ]
        team_rows.append({"id": team_id[w.UNALLOCATED], "org_id": ORG_ID, "name": w.UNALLOCATED,
                          "is_system": True, "budget": None})
        conn.execute(
            text("""
                INSERT INTO teams (id, org_id, name, is_system, monthly_budget_usd)
                VALUES (:id, :org_id, :name, :is_system, :budget)
                ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, is_system = EXCLUDED.is_system,
                    monthly_budget_usd = EXCLUDED.monthly_budget_usd
            """),
            team_rows,
        )

        eng_rows = [
            {"id": w.uid("engineer", w.ORG_SLUG, e.email), "org_id": ORG_ID, "team_id": team_id[e.team],
             "email": e.email, "login": e.github_login, "name": e.display_name,
             "started_on": e.started_on, "unalloc": False}
            for e in engineers
        ]
        eng_rows.append({"id": w.uid("engineer", w.ORG_SLUG, w.UNALLOCATED), "org_id": ORG_ID,
                         "team_id": team_id[w.UNALLOCATED], "email": w.UNALLOCATED_EMAIL, "login": None,
                         "name": w.UNALLOCATED, "started_on": w.PRE_WINDOW_START, "unalloc": True})
        conn.execute(
            text("""
                INSERT INTO engineers (id, org_id, team_id, email, github_login, display_name, started_on,
                                       is_unallocated)
                VALUES (:id, :org_id, :team_id, :email, :login, :name, :started_on, :unalloc)
                ON CONFLICT (id) DO UPDATE SET team_id = EXCLUDED.team_id, email = EXCLUDED.email,
                    github_login = EXCLUDED.github_login, display_name = EXCLUDED.display_name,
                    started_on = EXCLUDED.started_on, is_unallocated = EXCLUDED.is_unallocated
            """),
            eng_rows,
        )

        conn.execute(
            text("""
                INSERT INTO vendors (id, code, display_name, billing_model, billing_timezone,
                                     expected_lag_hours, stale_after_hours, failed_after_consecutive_failures)
                VALUES (:id, :code, :name, :billing_model, :tz, :lag, :stale, :failed)
                ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name,
                    billing_model = EXCLUDED.billing_model, billing_timezone = EXCLUDED.billing_timezone,
                    expected_lag_hours = EXCLUDED.expected_lag_hours,
                    stale_after_hours = EXCLUDED.stale_after_hours,
                    failed_after_consecutive_failures = EXCLUDED.failed_after_consecutive_failures
            """),
            [{"id": vendor_id[v.code], "code": v.code, "name": v.display_name,
              "billing_model": v.billing_model, "tz": v.billing_timezone, "lag": v.expected_lag_hours,
              "stale": v.stale_after_hours, "failed": v.failed_after_consecutive_failures}
             for v in w.VENDORS],
        )

        conn.execute(
            text("""
                INSERT INTO models (id, vendor_id, code, display_name, model_kind)
                VALUES (:id, :vendor_id, :code, :name, :kind)
                ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name,
                    model_kind = EXCLUDED.model_kind
            """),
            [{"id": model_id[m.code], "vendor_id": vendor_id[m.vendor], "code": m.code,
              "name": m.display_name, "kind": m.kind} for m in w.MODELS],
        )

        conn.execute(
            text("""
                INSERT INTO model_pricing_versions
                    (id, model_id, effective_from, effective_to, pricing_unit, unit_price_usd,
                     input_per_mtok_usd, output_per_mtok_usd, cache_read_per_mtok_usd,
                     cache_write_per_mtok_usd, change_reason)
                VALUES (:id, :model_id, :eff_from, :eff_to, :unit, :unit_price, :inp, :outp, :cr, :cw, :reason)
                ON CONFLICT (id) DO UPDATE SET effective_from = EXCLUDED.effective_from,
                    effective_to = EXCLUDED.effective_to, pricing_unit = EXCLUDED.pricing_unit,
                    unit_price_usd = EXCLUDED.unit_price_usd, input_per_mtok_usd = EXCLUDED.input_per_mtok_usd,
                    output_per_mtok_usd = EXCLUDED.output_per_mtok_usd,
                    cache_read_per_mtok_usd = EXCLUDED.cache_read_per_mtok_usd,
                    cache_write_per_mtok_usd = EXCLUDED.cache_write_per_mtok_usd,
                    change_reason = EXCLUDED.change_reason
            """),
            [{"id": w.uid("price", p.model, p.effective_from.isoformat()), "model_id": model_id[p.model],
              "eff_from": p.effective_from, "eff_to": p.effective_to, "unit": p.unit,
              "unit_price": p.unit_price, "inp": p.input_mtok, "outp": p.output_mtok,
              "cr": p.cache_read_mtok, "cw": p.cache_write_mtok, "reason": p.reason}
             for p in w.PRICES],
        )

        conn.execute(
            text("""
                INSERT INTO contracts_and_pools
                    (id, org_id, vendor_id, name, contract_type, starts_on, seats_purchased,
                     pool_units_per_seat, pool_unit, pool_cycle, monthly_budget_usd)
                VALUES (:id, :org_id, :vendor_id, :name, :type, :starts_on, :seats, :pool, :pool_unit,
                        :pool_cycle, :budget)
                ON CONFLICT (id) DO UPDATE SET contract_type = EXCLUDED.contract_type,
                    seats_purchased = EXCLUDED.seats_purchased,
                    pool_units_per_seat = EXCLUDED.pool_units_per_seat, pool_unit = EXCLUDED.pool_unit,
                    pool_cycle = EXCLUDED.pool_cycle, monthly_budget_usd = EXCLUDED.monthly_budget_usd
            """),
            [{"id": w.uid("contract", c.vendor, c.name), "org_id": ORG_ID, "vendor_id": vendor_id[c.vendor],
              "name": c.name, "type": c.contract_type, "starts_on": w.CONTRACT_STARTS_ON,
              "seats": c.seats_purchased, "pool": c.pool_units_per_seat,
              "pool_unit": "REQUESTS" if c.pool_units_per_seat is not None else None,
              "pool_cycle": "CALENDAR_MONTH_UTC" if c.pool_units_per_seat is not None else None,
              "budget": c.monthly_budget_usd} for c in w.CONTRACTS],
        )

    return {"organizations": 1, "teams": len(team_rows), "engineers": len(eng_rows),
            "vendors": len(w.VENDORS), "models": len(w.MODELS), "pricing_versions": len(w.PRICES),
            "contracts": len(w.CONTRACTS)}


def main() -> int:
    engine = make_engine(get_settings().database_url)
    counts = seed_reference_data(engine)
    print("seeded:", ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
