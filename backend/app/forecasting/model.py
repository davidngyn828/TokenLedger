"""Forecast model: seat baseline + weekday-adjusted robust variable trend + empirical intervals.

Floats live ONLY inside this module (numpy/statsmodels need them). Inputs are read from Decimal
facts at the boundary (data.py) and outputs are quantized to NUMERIC(14,6) Decimals at the other
boundary (engine.py). Forecast numbers are estimates, never reconciled against facts.

VARIABLE spend (usage + overage), per scope:
  1. weekday factors: median of y_t / centred-7-day-mean, by weekday, normalised to mean 1
  2. deseasonalise: z_t = y_t / factor(weekday)
  3. winsorise z at median + 3 robust-sigma (so a one-off runaway agent or a pool-exhaustion burst
     does not get extrapolated for a year), then fit a linear trend with a Huber robust regression
     (statsmodels RLM)
  4. the BODY of the residuals, r_t = winsorised z_t / trend_t, is block-bootstrapped for day-level noise
  5. the clipped spikes are NOT dropped: each run of consecutive clipped days is an "episode". Future
     paths start episodes at a prior-shrunk observed rate and replay observed episode shapes and sizes, so
     one-off events (a runaway agent, a pool exhaustion) raise the upper tail but not the median
  6. empirical intervals: N simulated paths. Each path re-fits the trend on a bootstrapped synthetic
     history (trend uncertainty), adds bootstrapped future noise and any spike episodes.
     p10/p50/p90 are quantiles across paths, per day and per month sum.

SEAT baseline, per seat model: current seats (median of last 7 days) x price in force at the origin
/ days-in-month, with seat-count uncertainty bootstrapped from the empirical weekly seat changes.
"""

import calendar
import math
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd
import statsmodels.api as sm

QUANTILES = (0.1, 0.5, 0.9)
BLOCK = 7  # bootstrap block length: keeps weekly autocorrelation in the residuals
MIN_WF = 0.05
# Spike-episode rate is shrunk toward zero: episodes / (history_days + SPIKE_PRIOR_DAYS). One runaway in
# 12 weeks is not evidence of a 4%-of-days hazard; with a one-year prior it implies ~1 per year.
SPIKE_PRIOR_DAYS = 365


@dataclass(frozen=True)
class VariableFit:
    a: float  # trend intercept at t=0 (first history day), deseasonalised $/day
    b: float  # trend slope, $/day per day
    weekday_factors: np.ndarray  # shape (7,), index = date.weekday(), mean 1
    ratios: np.ndarray  # body residuals: winsorised y / (trend * factor)
    n: int  # history length in days
    spike_rate: float = 0.0  # episode starts per day, as observed
    episodes: np.ndarray = None  # (n_episodes, max_len) excess-over-cap ratios, zero padded


def _weekday_factors(y: pd.Series) -> np.ndarray:
    if len(y) < 28:
        return np.ones(7)
    ma = y.rolling(7, center=True).mean()
    ratio = (y / ma).where(ma > 1e-9).dropna()
    if ratio.empty:
        return np.ones(7)
    wf = ratio.groupby(ratio.index.day_of_week).median().reindex(range(7)).fillna(1.0).to_numpy()
    wf = np.maximum(wf, MIN_WF)
    return wf / wf.mean()


def fit_variable(y: pd.Series, fit_days: int | None = None) -> VariableFit:
    """y: daily variable spend, contiguous DatetimeIndex, dollars as floats."""
    if fit_days:
        y = y.tail(fit_days)
    n = len(y)
    wf = _weekday_factors(y)
    wf_t = wf[y.index.day_of_week]
    z = y / wf_t
    med = z.rolling(28, center=True, min_periods=7).median()
    scale = max((z - med).abs().median() * 1.4826, 0.05 * max(float(med.median()), 1e-9))
    cap = (med + 3 * scale).fillna(np.inf).to_numpy()
    z_arr = z.to_numpy()
    zc = np.minimum(z_arr, cap)
    t = np.arange(n, dtype=float)
    if not np.any(zc > 0):
        a = b = 0.0
    else:
        a, b = sm.RLM(zc, sm.add_constant(t), M=sm.robust.norms.HuberT()).fit().params
    trend = np.maximum(a + b * t, 0.0)
    denom = trend * wf_t
    ok = denom > max(0.01 * float(np.mean(denom)), 1e-6)
    ratios = np.clip(zc[ok] / trend[ok], 0.0, 25.0)
    if len(ratios) < 14:
        ratios = np.ones(1)
    # spike episodes: runs of consecutive clipped days, as excess multiples of the trend level
    clipped = (z_arr > cap) & (trend > 0) & ok
    excess = np.where(clipped, np.clip((z_arr - np.where(np.isfinite(cap), cap, 0)) / np.maximum(trend, 1e-9),
                                        0.0, 50.0), 0.0)
    runs, cur = [], []
    for flag, ex in zip(clipped, excess):
        if flag:
            cur.append(ex)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    episodes = np.zeros((len(runs), max((len(r) for r in runs), default=1)))
    for i, r in enumerate(runs):
        episodes[i, : len(r)] = r
    return VariableFit(float(a), float(b), wf, ratios, n, len(runs) / (n + SPIKE_PRIOR_DAYS), episodes)


def _block_bootstrap(values: np.ndarray, length: int, n_sims: int, rng: np.random.Generator) -> np.ndarray:
    block = min(BLOCK, len(values))
    nb = math.ceil(length / block)
    starts = rng.integers(0, len(values) - block + 1, size=(n_sims, nb))
    idx = starts[:, :, None] + np.arange(block)[None, None, :]
    return values[idx].reshape(n_sims, nb * block)[:, :length]


def simulate_variable(fit: VariableFit, future: pd.DatetimeIndex, n_sims: int,
                      rng: np.random.Generator) -> np.ndarray:
    """(n_sims, len(future)) simulated daily variable spend."""
    n, h = fit.n, len(future)
    t_hist = np.arange(n, dtype=float)
    level = np.maximum(fit.a + fit.b * t_hist, 0.0)
    z_star = level[None, :] * _block_bootstrap(fit.ratios, n, n_sims, rng)  # deseasonalised synthetic history
    tc = t_hist - t_hist.mean()
    b_s = (z_star * tc).sum(axis=1) / (tc**2).sum()
    a_s = z_star.mean(axis=1) - b_s * t_hist.mean()
    t_f = np.arange(n, n + h, dtype=float)
    lvl = np.maximum(a_s[:, None] + b_s[:, None] * t_f[None, :], 0.0)
    seasonal = lvl * fit.weekday_factors[future.day_of_week][None, :]
    out = seasonal * _block_bootstrap(fit.ratios, h, n_sims, rng)
    if fit.spike_rate > 0 and fit.episodes is not None and len(fit.episodes):
        starts = rng.random((n_sims, h)) < fit.spike_rate
        which = rng.integers(0, len(fit.episodes), size=(n_sims, h))
        spike = np.zeros((n_sims, h))
        for k in range(fit.episodes.shape[1]):
            vals = fit.episodes[which, k] * starts
            if k == 0:
                spike += vals
            else:
                spike[:, k:] += vals[:, : h - k]
        out += spike * seasonal
    return out


def simulate_seats(counts: pd.Series, unit_price: float, future: pd.DatetimeIndex, n_sims: int,
                   rng: np.random.Generator) -> np.ndarray:
    """(n_sims, len(future)) simulated daily seat-fee cost for ONE seat model."""
    h = len(future)
    now = float(np.median(counts.tail(7)))
    weekly = counts.to_numpy()[::-1][::7][::-1]  # samples every 7 days, ending at the last day
    deltas = np.diff(weekly)
    if len(deltas) == 0:
        deltas = np.zeros(1)
    steps = rng.choice(deltas, size=(n_sims, math.ceil(h / 7)))
    seats = np.maximum(now + np.cumsum(steps, axis=1), 0.0)
    seats = np.repeat(seats, 7, axis=1)[:, :h]
    dim = np.array([calendar.monthrange(d.year, d.month)[1] for d in future], dtype=float)
    return seats * unit_price / dim[None, :]


def quantiles(paths: np.ndarray, axis: int = 0) -> np.ndarray:
    return np.quantile(paths, QUANTILES, axis=axis)


def month_sums(paths: np.ndarray, future: pd.DatetimeIndex, months: list[date]) -> np.ndarray:
    """(n_sims, len(months)): each path's total over the days of each (fully covered) month."""
    key = np.array([date(d.year, d.month, 1) for d in future])
    return np.stack([paths[:, key == m].sum(axis=1) for m in months], axis=1)
