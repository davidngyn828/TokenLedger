"""Vendor chaos mock server.

One ASGI app serving all three vendors from the generated raw files:

    GET /{vendor}/records?start=YYYY-MM-DD&end=YYYY-MM-DD&cursor=&page_size=

Realism it reproduces:
  * reporting lag    a record is invisible until its published_at <= server clock;
                     `data_through` tells the client how far the vendor claims completeness
  * vendor clocks    window params are vendor-local dates (Claude Code: Los Angeles billing dates)
  * rate limiting    every Nth request -> 429 + Retry-After
  * flaky pages      transient 500s on chosen pages, permanently failing pages, hard outages
  * sloppy paging    optional duplicate rows re-sent at the top of the next page

Chaos is counter-based, never random, so every failure scenario is reproducible in tests.
"""

import json
import os
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

from app.vendors.adapters import VENDOR_CODES, event_utc, native_date

LAG_HOURS = {"copilot": 48, "cursor": 24, "claude_code": 12}


@dataclass
class ChaosConfig:
    rate_limit_every: int = 0  # every Nth request (all vendors) gets a 429; 0 = off
    retry_after_seconds: int = 1
    transient_failures: dict[int, int] = field(default_factory=dict)  # page index -> 500s to serve first
    permanent_failed_pages: set[int] = field(default_factory=set)  # page index -> always 500
    outage_vendors: set[str] = field(default_factory=set)  # always 503
    duplicate_rows_per_page: int = 0  # re-send the previous page's last N rows


def chaos_profile(name: str) -> ChaosConfig:
    if name == "none":
        return ChaosConfig()
    if name == "default":
        return ChaosConfig(rate_limit_every=7, transient_failures={1: 2}, duplicate_rows_per_page=2)
    raise ValueError(f"unknown chaos profile {name!r}")


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(raw_dir: Path, vendor: str) -> list[tuple[datetime, dict]]:
    rows = [json.loads(line) for line in (raw_dir / vendor / "records.jsonl").read_text().splitlines()]
    keyed = [(event_utc(vendor, r), r) for r in rows]
    keyed.sort(key=lambda kr: kr[0])  # stable: preserves file order within an instant
    return keyed


def create_app(
    raw_dir: Path,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    chaos: ChaosConfig | None = None,
) -> FastAPI:
    app = FastAPI(title="TokenLedger vendor chaos mock")
    app.state.chaos = chaos or ChaosConfig()
    app.state.request_count = 0
    app.state.transient_left = defaultdict(dict)  # vendor/query -> {page: remaining}
    data = {v: _load(Path(raw_dir), v) for v in VENDOR_CODES}

    @app.get("/{vendor}/records")
    def records(
        vendor: str,
        start: date,
        end: date,
        cursor: str | None = None,
        page_size: int = Query(1000, ge=1, le=5000),
    ):
        if vendor not in data:
            raise HTTPException(404, f"unknown vendor {vendor}")
        cfg: ChaosConfig = app.state.chaos
        app.state.request_count += 1
        if cfg.rate_limit_every and app.state.request_count % cfg.rate_limit_every == 0:
            return JSONResponse({"error": "rate_limited"}, 429,
                                headers={"Retry-After": str(cfg.retry_after_seconds)})
        if vendor in cfg.outage_vendors:
            return JSONResponse({"error": "outage"}, 503)

        offset = int(cursor) if cursor else 0
        page = offset // page_size
        if page in cfg.permanent_failed_pages:
            return JSONResponse({"error": "internal"}, 500)
        left = app.state.transient_left[f"{vendor}:{start}:{end}:{page_size}"]
        left.setdefault(page, cfg.transient_failures.get(page, 0))
        if left[page] > 0:
            left[page] -= 1
            return JSONResponse({"error": "internal"}, 500)

        now = clock()
        now_s = _iso_z(now)
        visible = [
            r for _, r in data[vendor]
            if start <= native_date(vendor, r) <= end and r["published_at"] <= now_s
        ]
        chunk = visible[offset: offset + page_size]
        if cfg.duplicate_rows_per_page and offset > 0:
            chunk = visible[max(0, offset - cfg.duplicate_rows_per_page): offset] + chunk
        nxt = offset + page_size
        # Completeness horizon: everything that ended before (now - lag) has been published.
        through = (now - timedelta(hours=LAG_HOURS[vendor])).replace(minute=0, second=0, microsecond=0)
        return {
            "records": chunk,
            "next_cursor": str(nxt) if nxt < len(visible) else None,
            "data_through": _iso_z(through),
        }

    return app


def app_from_env() -> FastAPI:
    """uvicorn --factory entry point. MOCK_RAW_DIR, MOCK_CHAOS, MOCK_CLOCK (ISO, optional)."""
    fixed = os.environ.get("MOCK_CLOCK")
    clock = (lambda: datetime.fromisoformat(fixed)) if fixed else (lambda: datetime.now(UTC))
    return create_app(Path(os.environ.get("MOCK_RAW_DIR", "data/raw")), clock,
                      chaos_profile(os.environ.get("MOCK_CHAOS", "default")))
