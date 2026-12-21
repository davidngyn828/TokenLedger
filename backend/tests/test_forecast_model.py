"""Pure-model tests on synthetic series with KNOWN structure: no database."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from app.forecasting import model as fm
from app.forecasting.engine import horizon

WEEKDAY = np.array([1.2, 1.25, 1.2, 1.15, 1.1, 0.05, 0.05])  # Mon..Sun shape (weekend ~ off)


def make_series(n=140, level=300.0, slope=0.0, noise=0.08, seed=1, start="2026-01-05"):
    rng = np.random.default_rng(seed)
    idx = pd.date_range(start, periods=n, freq="D")
    base = (level + slope * np.arange(n)) * (WEEKDAY / WEEKDAY.mean())[idx.day_of_week]
    return pd.Series(base * rng.lognormal(0, noise, n), index=idx)


def test_weekday_factors_are_recovered_and_normalised():
    fit = fm.fit_variable(make_series(n=200, noise=0.05))
    assert fit.weekday_factors.mean() == pytest.approx(1.0)
    want = WEEKDAY / WEEKDAY.mean()
    assert np.abs(fit.weekday_factors - want).max() < 0.08
    assert fit.weekday_factors[5] < 0.2 < fit.weekday_factors[0]  # weekends are quiet


def test_trend_slope_is_recovered():
    fit = fm.fit_variable(make_series(n=180, level=200, slope=1.0, noise=0.05))
    assert fit.b == pytest.approx(1.0, abs=0.25)


def test_one_off_spike_is_not_extrapolated_but_stays_in_the_tail():
    clean = make_series(n=140, level=300, seed=3)
    spiked = clean.copy()
    spiked.iloc[-12:-6] += 3000  # a runaway agent: ~10x for six days
    fut = pd.date_range(clean.index[-1] + pd.Timedelta(days=1), periods=60, freq="D")
    q = {}
    for name, y in (("clean", clean), ("spiked", spiked)):
        paths = fm.simulate_variable(fm.fit_variable(y), fut, 400, np.random.default_rng(0))
        q[name] = fm.quantiles(paths.sum(axis=1), axis=0)  # 60-day totals
    assert q["spiked"][1] == pytest.approx(q["clean"][1], rel=0.12)  # median barely moves
    assert q["spiked"][2] > q["clean"][2]  # but the upper tail remembers the risk


def test_quantiles_are_ordered_and_deterministic():
    fit = fm.fit_variable(make_series())
    fut = pd.date_range("2026-06-01", periods=90, freq="D")
    a = fm.quantiles(fm.simulate_variable(fit, fut, 300, np.random.default_rng(7)))
    b = fm.quantiles(fm.simulate_variable(fit, fut, 300, np.random.default_rng(7)))
    assert (a == b).all()
    assert (a[0] <= a[1]).all() and (a[1] <= a[2]).all() and (a >= 0).all()


def test_interval_calibration_on_known_noise():
    """Out-of-sample, the nominal 80% interval should cover roughly 80% of days."""
    covered = total = 0
    for seed in range(12):
        y = make_series(n=150, level=250, slope=0.5, noise=0.12, seed=seed)
        train, test = y.iloc[:120], y.iloc[120:]
        paths = fm.simulate_variable(fm.fit_variable(train), test.index, 300, np.random.default_rng(seed))
        lo, _, hi = fm.quantiles(paths)
        covered += int(((test.to_numpy() >= lo) & (test.to_numpy() <= hi)).sum())
        total += len(test)
    assert 0.68 <= covered / total <= 0.92


def test_degenerate_inputs_do_not_crash():
    fut = pd.date_range("2026-06-01", periods=30, freq="D")
    zeros = pd.Series(0.0, index=pd.date_range("2026-01-01", periods=60, freq="D"))
    assert fm.simulate_variable(fm.fit_variable(zeros), fut, 50, np.random.default_rng(0)).sum() == 0
    short = pd.Series(np.arange(10.0) + 1, index=pd.date_range("2026-01-01", periods=10, freq="D"))
    out = fm.simulate_variable(fm.fit_variable(short), fut, 50, np.random.default_rng(0))
    assert np.isfinite(out).all() and (out >= 0).all()


# ------------------------------------------------------------------ seat baseline
def seats_series(values, start="2026-01-01"):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="D"), dtype=float)


def test_constant_seats_give_exact_prorated_zero_width_baseline():
    fut = pd.date_range("2027-02-26", periods=6, freq="D")  # crosses Feb(28) -> Mar(31)
    paths = fm.simulate_seats(seats_series([10] * 60), 19.0, fut, 100, np.random.default_rng(0))
    q = fm.quantiles(paths)
    assert (q[0] == q[2]).all()  # nothing to be uncertain about
    assert q[1][0] == pytest.approx(10 * 19 / 28) and q[1][-1] == pytest.approx(10 * 19 / 31)


def test_hiring_history_widens_seat_uncertainty():
    values = [50] * 40 + [52] * 30 + [53] * 30 + [56] * 40
    fut = pd.date_range("2026-06-01", periods=120, freq="D")
    q = fm.quantiles(fm.simulate_seats(seats_series(values), 19.0, fut, 400, np.random.default_rng(0)))
    assert q[2][-1] > q[0][-1] and q[0][0] == pytest.approx(56 * 19 / 30)  # starts at current seats


def test_month_sums_equal_sum_of_paths():
    fut = pd.date_range("2026-12-29", periods=6, freq="D")  # Dec 29-31, Jan 1-3
    paths = np.arange(12.0).reshape(2, 6)
    got = fm.month_sums(paths, fut, [date(2026, 12, 1), date(2027, 1, 1)])
    assert got.tolist() == [[3.0, 12.0], [21.0, 30.0]]  # row 2 = 6..11: Dec 29-31 -> 21, Jan 1-3 -> 30


# ------------------------------------------------------------------ horizon
@pytest.mark.parametrize("as_of,first_day,last_day,first_month", [
    (date(2026, 12, 20), date(2026, 12, 21), date(2027, 12, 31), date(2027, 1, 1)),
    (date(2026, 12, 31), date(2027, 1, 1), date(2027, 12, 31), date(2027, 1, 1)),
    (date(2026, 11, 30), date(2026, 12, 1), date(2027, 11, 30), date(2026, 12, 1)),
    (date(2027, 1, 15), date(2027, 1, 16), date(2028, 1, 31), date(2027, 2, 1)),
])
def test_horizon_is_twelve_full_calendar_months(as_of, first_day, last_day, first_month):
    days, months = horizon(as_of)
    assert days[0].date() == first_day and days[-1].date() == last_day
    assert len(months) == 12 and months[0] == first_month
    assert all(m.day == 1 for m in months)
