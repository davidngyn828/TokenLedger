"""CLI: python -m app.ingest --vendor all --start 2026-06-24 --end 2026-12-20 [--vendor-url URL]"""

import argparse
import sys
from datetime import UTC, date, datetime

import httpx

from app.config import get_settings
from app.db import make_engine
from app.ingestion import sync_vendor
from app.synth import world as w
from app.vendors.adapters import VENDOR_CODES
from app.vendors.client import VendorClient


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m app.ingest")
    p.add_argument("--vendor", default="all", choices=["all", *VENDOR_CODES])
    p.add_argument("--start", type=date.fromisoformat, default=w.WINDOW_START)
    p.add_argument("--end", type=date.fromisoformat, default=w.WINDOW_END)
    p.add_argument("--vendor-url", default="http://localhost:9000")
    args = p.parse_args()

    engine = make_engine(get_settings().database_url)
    client = VendorClient(httpx.Client(base_url=args.vendor_url, timeout=30))
    failed = False
    for vendor in VENDOR_CODES if args.vendor == "all" else [args.vendor]:
        out = sync_vendor(engine, client, org_slug=w.ORG_SLUG, vendor=vendor, start=args.start,
                          end=args.end, now=datetime.now(UTC))
        f = out.fetch
        print(f"{vendor:12} {out.status:9} committed {out.committed_from}..{out.committed_to} "
              f"facts={out.facts_written} pages={f.pages_fetched if f else 0} "
              f"429s={f.rate_limit_hits if f else 0} retries={f.retries if f else 0}"
              + (f" error={out.error}" if out.error else ""))
        failed |= out.status == "FAILED"
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
