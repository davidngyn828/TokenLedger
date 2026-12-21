import argparse
import json
import sys
from pathlib import Path

from app.synth.generate import generate


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.synth")
    sub = parser.add_subparsers(dest="cmd", required=True)
    gen = sub.add_parser("generate", help="write the 180-day raw vendor data + truth files")
    gen.add_argument("--out", type=Path, default=Path("data/raw"))
    args = parser.parse_args()

    summary = generate(args.out)
    print(json.dumps({k: summary[k] for k in ("window", "totals_usd", "grand_total_usd",
                                              "unallocated_total_usd")}, indent=2))
    print(f"wrote {args.out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
