"""Walk-forward backtest: no leakage, honest metrics, stored results."""

from datetime import timedelta
from decimal import Decimal

import pandas as pd
from sqlalchemy import text

from app.forecasting import backtest as bt
from app.forecasting import data as fd
from app.forecasting import engine as fe
from app.seed import ORG_ID
from app.synth import world as w

SIMS = 150


def test_no_leakage_each_fold_sees_only_the_past(full, monkeypatch):
    h, _ = full
    seen = []
    real = fe.forecast_history

    def spy(hist, scope, prices, *, days, **kw):
        seen.append((hist.as_of, hist.variable.index.max().date(), max(hist.seats["copilot-business-seat"].index).date()
                     if "copilot-business-seat" in hist.seats else None, days[0].date(), days[-1].date()))
        return real(hist, scope, prices, days=days, **kw)

    monkeypatch.setattr(fe, "forecast_history", spy)
    bt.run_backtests(h.engine, w.ORG_SLUG, horizons=(28,), scope_types=("ORG",), n_sims=50, persist=False)
    assert len(seen) == 10
    for origin, var_max, seat_max, first_target, last_target in seen:
        assert var_max == origin and (seat_max in (None, origin))  # history ends AT the origin
        assert first_target == origin + timedelta(days=1)  # forecast starts the next day
        assert last_target == origin + timedelta(days=28)
    origins = [s[0] for s in seen]
    assert origins[0] == w.WINDOW_START + timedelta(days=83)  # 84 training days
    assert [b - a for a, b in zip(origins, origins[1:])] == [timedelta(days=7)] * 9
    assert origins[-1] + timedelta(days=28) <= w.WINDOW_END


def test_seat_prices_at_origin_ignore_later_repricing():
    versions = [("s", w.WINDOW_START, w.WINDOW_START + timedelta(days=9), 19.0),
                ("s", w.WINDOW_START + timedelta(days=10), None, 25.0)]
    assert fd.price_at(versions, w.WINDOW_START + timedelta(days=5)) == {"s": 19.0}
    assert fd.price_at(versions, w.WINDOW_START + timedelta(days=50)) == {"s": 25.0}


def test_backtest_metrics_are_sane_and_stored(full):
    h, _ = full
    res = bt.run_backtests(h.engine, w.ORG_SLUG, horizons=(28, 56), scope_types=("ORG", "VENDOR"), n_sims=SIMS)
    by = {(r.scope.label, r.horizon_days): r for r in res}
    org = by[("org:acme", 28)]
    assert org.n_folds == 10 and by[("org:acme", 56)].n_folds == 6
    assert 0 < org.wape < 0.25
    assert abs(org.wape - org.naive_wape) < 0.05  # as good as seasonal-naive within noise (see README)
    assert 0.6 <= org.coverage <= 0.95  # nominal 0.80
    assert 0 <= org.horizon_sum_coverage <= 1
    with h.engine.connect() as c:
        row = c.execute(text("""
            SELECT * FROM forecast_backtest_runs WHERE scope_type = 'ORG' AND horizon_days = 28
            ORDER BY run_at DESC LIMIT 1""")).mappings().one()
    assert row["nominal_coverage"] == Decimal("0.800000")
    assert isinstance(row["wape"], Decimal) and row["wape"] == bt.ratio(org.wape)
    assert row["empirical_coverage"] == bt.ratio(org.coverage)
    assert len(row["fold_metrics"]) == row["n_folds"] == 10
    assert row["params"]["naive_wape"] == round(org.naive_wape, 6)
    assert row["scope_id"] == ORG_ID


def test_near_deterministic_seat_vendors_are_not_scored_as_misses(full):
    """Zero-width intervals on exact seat cost must still count as covered (half-cent tolerance)."""
    h, _ = full
    res = bt.run_backtests(h.engine, w.ORG_SLUG, horizons=(28,), scope_types=("VENDOR",), n_sims=SIMS, persist=False)
    copilot = next(r for r in res if r.scope.label == "vendor:copilot")
    assert copilot.coverage >= 0.8 and copilot.wape < 0.05


def test_backtest_is_reproducible(full):
    h, _ = full
    kw = dict(horizons=(28,), scope_types=("ORG",), n_sims=SIMS, persist=False)
    a = bt.run_backtests(h.engine, w.ORG_SLUG, **kw)[0]
    b = bt.run_backtests(h.engine, w.ORG_SLUG, **kw)[0]
    assert (a.wape, a.bias, a.coverage) == (b.wape, b.bias, b.coverage)
