"""Walk-forward (expanding window) backtest. At each origin the model sees ONLY facts dated <= origin
and seat prices in force at the origin, forecasts the next `horizon_days`, and is scored against what
actually happened. Metrics are pooled across folds and stored in forecast_backtest_runs.

  WAPE      sum|actual - p50| / sum(actual)           (daily TOTAL spend; 0 = perfect)
  bias      (sum p50 - sum actual) / sum actual        (>0 = over-forecast)
  coverage  share of days with actual inside [p10, p90]   (nominal 0.80)
Also stored: the same for the horizon SUM (the number a budget owner cares about) and a
seasonal-naive benchmark ("same weekday, mean of the last 4 weeks") so the model has to earn its keep.
"""

import json
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import Engine, text

from app.forecasting import data as fd
from app.forecasting import engine as fe

_SIX = Decimal("0.000001")
COVER_TOL = 0.005  # half a cent: seat cost is near-deterministic, so intervals can be (almost) zero-width


def ratio(x: float) -> Decimal:
    return Decimal(repr(float(x))).quantize(_SIX, rounding=ROUND_HALF_UP)


@dataclass
class BacktestResult:
    scope: fd.Scope
    horizon_days: int
    n_folds: int
    wape: float
    bias: float
    coverage: float
    horizon_sum_wape: float
    horizon_sum_coverage: float
    naive_wape: float
    folds: list[dict]
    history_start: date
    history_end: date


def _naive(total_hist: pd.Series, days: pd.DatetimeIndex) -> np.ndarray:
    out = []
    for d in days:
        same = total_hist[total_hist.index.day_of_week == d.weekday()].tail(4)
        out.append(float(same.mean()))
    return np.array(out)


def backtest_scope(frame: pd.DataFrame, scope: fd.Scope, price_versions, *, horizon_days: int,
                   initial_train_days: int = 84, step_days: int = 7, n_sims: int = fe.DEFAULT_SIMS,
                   fit_days: int | None = fe.DEFAULT_FIT_DAYS, seed: int = 20260624) -> BacktestResult:
    first, last = frame["date"].min().date(), frame["date"].max().date()
    actual = fd.scope_total(frame, scope, first, last)
    folds, origin = [], first + timedelta(days=initial_train_days - 1)
    while origin + timedelta(days=horizon_days) <= last:
        hist = fd.history_for(frame[frame["date"] <= pd.Timestamp(origin)], scope, origin)
        days = pd.date_range(origin + timedelta(days=1), periods=horizon_days, freq="D")
        sf = fe.forecast_history(hist, scope, fd.price_at(price_versions, origin), days=days, n_sims=n_sims,
                                 seed=seed, fit_days=fit_days, keep_paths=True)
        a = actual.loc[days].to_numpy()
        p10, p50, p90 = sf.daily["TOTAL"]
        hs = sf.paths["TOTAL"].sum(axis=1)
        hs10, hs50, hs90 = np.quantile(hs, fe.fm.QUANTILES)
        naive = _naive(actual.loc[: pd.Timestamp(origin)], days)
        folds.append({
            "origin": origin.isoformat(), "actual_sum_usd": str(fe.usd(a.sum())),
            "abs_err": float(np.abs(a - p50).sum()), "naive_abs_err": float(np.abs(a - naive).sum()),
            "actual_sum": float(a.sum()), "p50_sum": float(p50.sum()),
            "covered_days": int(((a >= p10 - COVER_TOL) & (a <= p90 + COVER_TOL)).sum()),
            "hsum_abs_err": float(abs(hs50 - a.sum())), "hsum_in_interval": bool(hs10 - COVER_TOL <= a.sum() <= hs90 + COVER_TOL),
        })
        origin += timedelta(days=step_days)
    if not folds:
        raise ValueError(f"not enough history to backtest {scope.label}")
    tot_a = sum(f["actual_sum"] for f in folds)
    return BacktestResult(
        scope, horizon_days, len(folds),
        wape=sum(f["abs_err"] for f in folds) / tot_a,
        bias=(sum(f["p50_sum"] for f in folds) - tot_a) / tot_a,
        coverage=sum(f["covered_days"] for f in folds) / (horizon_days * len(folds)),
        horizon_sum_wape=sum(f["hsum_abs_err"] for f in folds) / tot_a,
        horizon_sum_coverage=sum(f["hsum_in_interval"] for f in folds) / len(folds),
        naive_wape=sum(f["naive_abs_err"] for f in folds) / tot_a,
        folds=[{k: v for k, v in f.items() if k in ("origin", "actual_sum_usd", "covered_days", "hsum_in_interval")}
               | {"wape": f["abs_err"] / f["actual_sum"], "naive_wape": f["naive_abs_err"] / f["actual_sum"],
                  "bias": (f["p50_sum"] - f["actual_sum"]) / f["actual_sum"]} for f in folds],
        history_start=first, history_end=last,
    )


def run_backtests(engine: Engine, org_slug: str, *, horizons=(28, 56), scope_types=("ORG", "VENDOR"),
                  n_sims: int = fe.DEFAULT_SIMS, fit_days: int | None = fe.DEFAULT_FIT_DAYS,
                  initial_train_days: int = 84, step_days: int = 7, persist: bool = True) -> list[BacktestResult]:
    with engine.connect() as c:
        org_id = c.execute(text("SELECT id FROM organizations WHERE slug = :s"), {"s": org_slug}).scalar_one()
        as_of = fd.common_as_of(c, org_id)
        frame = fd.load_frame(c, org_id, as_of)
        versions = fd.seat_price_versions(c)
        scopes = [s for s in fd.scopes(c, org_id, org_slug) if s.scope_type in scope_types]
    results = [backtest_scope(frame, s, versions, horizon_days=h, n_sims=n_sims, fit_days=fit_days,
                              initial_train_days=initial_train_days, step_days=step_days)
               for s in scopes for h in horizons]
    if persist:
        save(engine, org_id, results, n_sims, fit_days, initial_train_days, step_days)
    return results


def save(engine: Engine, org_id, results: list[BacktestResult], n_sims: int, fit_days, initial_train_days: int,
         step_days: int) -> list[UUID]:
    sql = text("""
        INSERT INTO forecast_backtest_runs
            (org_id, scope_type, scope_id, method_version, history_start, history_end, initial_train_days,
             horizon_days, step_days, n_folds, wape, bias, nominal_coverage, empirical_coverage,
             fold_metrics, params)
        VALUES (:org, :st, :sid, :mv, :hs, :he, :itd, :h, :step, :nf, :wape, :bias, 0.8, :cov,
                CAST(:folds AS jsonb), CAST(:params AS jsonb)) RETURNING id""")
    ids = []
    with engine.begin() as c:
        for r in results:
            params = {"n_sims": n_sims, "fit_days": fit_days, "block": fe.fm.BLOCK,
                      "naive_wape": round(r.naive_wape, 6), "horizon_sum_wape": round(r.horizon_sum_wape, 6),
                      "horizon_sum_coverage": round(r.horizon_sum_coverage, 6),
                      "scope": r.scope.label, "metric_basis": "daily TOTAL spend, pooled across folds"}
            ids.append(c.execute(sql, {
                "org": org_id, "st": r.scope.scope_type, "sid": r.scope.scope_id, "mv": fe.METHOD_VERSION,
                "hs": r.history_start, "he": r.history_end, "itd": initial_train_days, "h": r.horizon_days,
                "step": step_days, "nf": r.n_folds, "wape": ratio(r.wape), "bias": ratio(r.bias),
                "cov": ratio(r.coverage), "folds": json.dumps(r.folds), "params": json.dumps(params),
            }).scalar_one())
    return ids
