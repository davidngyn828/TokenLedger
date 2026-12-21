"""python -m app.forecasting forecast|backtest"""

import argparse
import sys
from datetime import date

from app.config import get_settings
from app.db import make_engine
from app.forecasting import engine as fe
from app.forecasting.backtest import run_backtests
from app.synth import world as w


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m app.forecasting")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("forecast", help="12-month forecast for org, vendors and teams; stored in `forecasts`")
    f.add_argument("--as-of", type=date.fromisoformat)
    f.add_argument("--sims", type=int, default=fe.DEFAULT_SIMS)
    b = sub.add_parser("backtest", help="walk-forward backtest; stored in `forecast_backtest_runs`")
    b.add_argument("--horizons", type=int, nargs="+", default=[28, 56])
    b.add_argument("--scopes", nargs="+", default=["ORG", "VENDOR"], choices=["ORG", "VENDOR", "TEAM"])
    b.add_argument("--sims", type=int, default=fe.DEFAULT_SIMS)
    b.add_argument("--no-save", action="store_true")
    args = p.parse_args()
    engine = make_engine(get_settings().database_url)

    if args.cmd == "forecast":
        run_id, res = fe.run_forecast(engine, w.ORG_SLUG, as_of=args.as_of, n_sims=args.sims)
        print(f"run {run_id}: {len(res)} scopes, as_of {res[0].as_of}, "
              f"{len(res[0].days)} days / {len(res[0].months)} months")
        org = res[0]
        for i, m in enumerate(org.months):
            lo, mid, hi = org.monthly["TOTAL"][:, i]
            print(f"  {m:%Y-%m}  p10 {lo:>10,.0f}  p50 {mid:>10,.0f}  p90 {hi:>10,.0f}")
    else:
        results = run_backtests(engine, w.ORG_SLUG, horizons=args.horizons, scope_types=tuple(args.scopes),
                                n_sims=args.sims, persist=not args.no_save)
        print(f"{'scope':22}{'h':>4}{'folds':>6}{'WAPE':>8}{'naive':>8}{'bias':>8}{'cov80':>7}{'sumWAPE':>9}{'sumCov':>8}")
        for r in results:
            print(f"{r.scope.label:22}{r.horizon_days:>4}{r.n_folds:>6}{r.wape:>8.3f}{r.naive_wape:>8.3f}"
                  f"{r.bias:>+8.3f}{r.coverage:>7.2f}{r.horizon_sum_wape:>9.3f}{r.horizon_sum_coverage:>8.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
