"""Forecast engine: History -> ScopeForecast (daily + monthly p10/p50/p90 per component) -> database."""

import zlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID, uuid4

import numpy as np
import pandas as pd
from sqlalchemy import Engine, text

from app.forecasting import data as fd
from app.forecasting import model as fm

METHOD_VERSION = "seat-baseline+weekday-robust-trend/v1"
DEFAULT_SIMS = 500
DEFAULT_FIT_DAYS: int | None = 84  # chosen by backtest sweep over {all,120,84,56,42,28}; see README
HORIZON_MONTHS = 12
COMPONENTS = ("SEAT_BASELINE", "VARIABLE", "TOTAL")
_SIX = Decimal("0.000001")


def usd(x: float) -> Decimal:
    """Float estimate -> money Decimal (NUMERIC(14,6))."""
    return Decimal(repr(float(x))).quantize(_SIX, rounding=ROUND_HALF_UP)


@dataclass
class ScopeForecast:
    scope: fd.Scope
    as_of: date
    days: pd.DatetimeIndex
    months: list[date]
    daily: dict[str, np.ndarray]  # component -> (3, H) rows are p10, p50, p90
    monthly: dict[str, np.ndarray]  # component -> (3, M)
    paths: dict[str, np.ndarray] = field(default_factory=dict)  # component -> (N, H), kept for backtests


def horizon(as_of: date, months: int = HORIZON_MONTHS) -> tuple[pd.DatetimeIndex, list[date]]:
    """Days from as_of+1 to the end of the Nth full calendar month after as_of's month."""
    first = date(as_of.year + as_of.month // 12, as_of.month % 12 + 1, 1)
    month_starts = []
    y, m = first.year, first.month
    for _ in range(months):
        month_starts.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    end = date(y, m, 1) - timedelta(days=1)
    return pd.date_range(as_of + timedelta(days=1), end, freq="D"), month_starts


def _seed(scope: fd.Scope, base: int) -> int:
    return (zlib.crc32(f"{scope.scope_type}:{scope.scope_id}".encode()) ^ base) & 0xFFFFFFFF


def forecast_history(hist: fd.History, scope: fd.Scope, prices: dict[str, float], *, days: pd.DatetimeIndex,
                     months: list[date] | None = None, n_sims: int = DEFAULT_SIMS, seed: int = 20260624,
                     fit_days: int | None = DEFAULT_FIT_DAYS, keep_paths: bool = False) -> ScopeForecast:
    rng = np.random.default_rng(_seed(scope, seed))
    fit = fm.fit_variable(hist.variable, fit_days)
    variable = fm.simulate_variable(fit, days, n_sims, rng)
    seat = np.zeros_like(variable)
    for code, counts in hist.seats.items():
        seat += fm.simulate_seats(counts, prices[code], days, n_sims, rng)
    paths = {"SEAT_BASELINE": seat, "VARIABLE": variable, "TOTAL": seat + variable}
    months = months or []
    return ScopeForecast(
        scope, hist.as_of, days, months,
        daily={c: fm.quantiles(p) for c, p in paths.items()},
        monthly={c: fm.quantiles(fm.month_sums(p, days, months)) for c, p in paths.items()} if months else {},
        paths=paths if keep_paths else {},
    )


def run_forecast(engine: Engine, org_slug: str, *, as_of: date | None = None, n_sims: int = DEFAULT_SIMS,
                 fit_days: int | None = DEFAULT_FIT_DAYS, seed: int = 20260624) -> tuple[UUID, list[ScopeForecast]]:
    """Forecast every scope (org, each vendor, each team) and persist one run."""
    with engine.connect() as c:
        org_id = c.execute(text("SELECT id FROM organizations WHERE slug = :s"), {"s": org_slug}).scalar_one()
        as_of = as_of or fd.common_as_of(c, org_id)
        frame = fd.load_frame(c, org_id, as_of)
        prices = fd.seat_prices(c, as_of)
        all_scopes = fd.scopes(c, org_id, org_slug)
    days, months = horizon(as_of)
    results = []
    for scope in all_scopes:
        try:
            hist = fd.history_for(frame, scope, as_of)
        except ValueError:
            continue  # a scope with no facts has nothing to forecast
        results.append(forecast_history(hist, scope, prices, days=days, months=months, n_sims=n_sims,
                                        seed=seed, fit_days=fit_days))
    run_id = save(engine, org_id, results)
    return run_id, results


_INSERT = text("""
    INSERT INTO forecasts (run_id, org_id, scope_type, scope_id, as_of_date, target_date, component,
                           granularity, p10_usd, p50_usd, p90_usd, method_version)
    VALUES (:run, :org, :st, :sid, :asof, :target, :comp, :gran, :p10, :p50, :p90, :mv)""")


def save(engine: Engine, org_id, results: list[ScopeForecast]) -> UUID:
    run_id = uuid4()
    rows = []
    for r in results:
        for gran, dates, table in (("DAY", [d.date() for d in r.days], r.daily),
                                   ("MONTH", r.months, r.monthly)):
            for comp, q in table.items():
                for i, d in enumerate(dates):
                    rows.append({"run": run_id, "org": org_id, "st": r.scope.scope_type,
                                 "sid": r.scope.scope_id, "asof": r.as_of, "target": d, "comp": comp,
                                 "gran": gran, "p10": usd(q[0, i]), "p50": usd(q[1, i]),
                                 "p90": usd(q[2, i]), "mv": METHOD_VERSION})
    with engine.begin() as c:
        c.execute(_INSERT, rows)
    return run_id
