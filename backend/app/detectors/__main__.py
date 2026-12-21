"""python -m app.detectors [--detector NAME ...] [--as-of YYYY-MM-DD]"""

import argparse
import sys
from datetime import date

from app.config import get_settings
from app.db import make_engine
from app.detectors.runner import DETECTORS, run_detectors
from app.synth import world as w


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m app.detectors")
    p.add_argument("--detector", nargs="+", choices=list(DETECTORS))
    p.add_argument("--as-of", type=date.fromisoformat)
    args = p.parse_args()
    as_of, alerts = run_detectors(make_engine(get_settings().database_url), w.ORG_SLUG, as_of=args.as_of,
                                  only=args.detector)
    print(f"as_of {as_of}: {len(alerts)} alert(s)")
    for a in sorted(alerts, key=lambda a: (a.detector, a.period_start)):
        print(f"  {a.severity:8} {a.status:8} {a.detector:16} impact ${a.impact or 0:>10,.2f}  {a.title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
