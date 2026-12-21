"""Forecast engine on the real 180-day ingested database."""

from datetime import date
from decimal import Decimal

import numpy as np
from sqlalchemy import text

from app.forecasting import data as fd
from app.forecasting import engine as fe
from app.reconciliation import reconcile
from app.seed import ORG_ID
from app.synth import world as w

SIMS = 200


def test_forecast_run_persists_complete_valid_rows(full):
    h, _ = full
    run_id, results = fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=SIMS)
    days, months = fe.horizon(date(2026, 12, 20))
    assert len(results) == 9  # org + 3 vendors + 5 teams (incl. UNALLOCATED)
    with h.engine.connect() as c:
        n = c.execute(text("SELECT count(*) FROM forecasts WHERE run_id = :r"), {"r": run_id}).scalar_one()
        assert n == 9 * 3 * (len(days) + 12)
        bad = c.execute(text("""
            SELECT count(*) FROM forecasts WHERE run_id = :r
              AND NOT (p10_usd <= p50_usd AND p50_usd <= p90_usd AND p10_usd >= 0)"""), {"r": run_id}).scalar_one()
        assert bad == 0
        per_scope = c.execute(text("""
            SELECT scope_type, count(DISTINCT scope_id) FROM forecasts WHERE run_id = :r GROUP BY 1"""),
            {"r": run_id}).all()
        months_n = c.execute(text("""
            SELECT count(DISTINCT target_date) FROM forecasts WHERE run_id = :r AND granularity = 'MONTH'"""),
            {"r": run_id}).scalar_one()
        sample = c.execute(text("SELECT p50_usd FROM forecasts WHERE run_id = :r LIMIT 1"), {"r": run_id}).scalar_one()
    assert dict(per_scope) == {"ORG": 1, "VENDOR": 3, "TEAM": 5}
    assert months_n == 12
    assert isinstance(sample, Decimal)  # money is Decimal end to end on the way out


def test_seat_baseline_starts_at_current_seats_times_price(full):
    h, _ = full
    _, results = fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=SIMS)
    copilot = next(r for r in results if r.scope.label == "vendor:copilot")
    seats = 60 + len(w.COPILOT_UNMAPPED_LOGINS)
    p10, p50, p90 = copilot.daily["SEAT_BASELINE"][:, 0]  # 2026-12-21 (31-day month)
    assert p50 == np.float64(seats * 19 / 31) or abs(p50 - seats * 19 / 31) < 1e-9
    assert p10 == p50  # hires only add seats, so the low end is "no change"


def test_forecast_is_deterministic(full):
    h, _ = full
    _, a = fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=SIMS)
    _, b = fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=SIMS)
    for x, y in zip(a, b):
        assert (x.daily["TOTAL"] == y.daily["TOTAL"]).all() and (x.monthly["TOTAL"] == y.monthly["TOTAL"]).all()


def test_next_month_forecast_is_in_the_range_of_recent_actuals(full):
    h, _ = full
    _, results = fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=SIMS)
    org = next(r for r in results if r.scope.scope_type == "ORG")
    with h.engine.connect() as c:
        nov = float(c.execute(text("""
            SELECT sum(cost_usd) FROM daily_spend_facts WHERE fact_date BETWEEN '2026-11-01' AND '2026-11-30'""")).scalar_one())
    p10, p50, p90 = org.monthly["TOTAL"][:, 0]  # Jan 2027
    assert 0.7 * nov < p50 < 1.4 * nov and p10 < p50 < p90


def test_total_is_consistent_with_its_components(full):
    h, _ = full
    _, results = fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=SIMS)
    org = next(r for r in results if r.scope.scope_type == "ORG")
    seat, var, tot = (org.monthly[c][1] for c in fe.COMPONENTS)
    assert np.allclose(tot, seat + var, rtol=0.03)  # medians of independent parts are ~additive


def test_forecasting_never_touches_facts(full):
    h, _ = full
    with h.engine.connect() as c:
        before = c.execute(text("SELECT count(*), sum(cost_usd) FROM daily_spend_facts")).one()
    fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=50)
    with h.engine.connect() as c:
        after = c.execute(text("SELECT count(*), sum(cost_usd) FROM daily_spend_facts")).one()
        assert reconcile(c, ORG_ID, w.WINDOW_START, w.WINDOW_END).ok
    assert tuple(before) == tuple(after)


def test_common_as_of_is_the_slowest_vendor(full):
    h, _ = full
    with h.engine.connect() as c:
        assert fd.common_as_of(c, ORG_ID) == w.WINDOW_END
