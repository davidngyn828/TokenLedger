import json
import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import Engine, text

from app.db import make_engine
from app.ingestion import sync_vendor
from app.migrate import apply_migrations
from app.seed import seed_reference_data
from app.synth import world as w
from app.synth.generate import generate
from app.vendors.client import VendorClient
from app.vendors.mock_server import ChaosConfig, create_app

ADMIN_URL = os.environ.get(
    "TOKENLEDGER_TEST_ADMIN_URL", "postgresql://tokenledger:tokenledger@localhost:5432/postgres"
)
# After the last event day + the longest vendor lag (Copilot 48h): everything is published.
CLOCK_FULL = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)


def _with_db(url: str, dbname: str) -> str:
    return url.rsplit("/", 1)[0] + "/" + dbname


@contextmanager
def new_database() -> Iterator[str]:
    """A throwaway, fully migrated database."""
    name = f"tokenledger_test_{uuid.uuid4().hex[:10]}"
    try:
        admin = psycopg.connect(ADMIN_URL, autocommit=True)
    except psycopg.OperationalError as exc:  # pragma: no cover
        pytest.skip(f"Postgres not reachable at {ADMIN_URL}: {exc}")
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = _with_db(ADMIN_URL, name)
    try:
        apply_migrations(url)
        yield url
    finally:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.close()


@pytest.fixture(scope="session")
def db_url() -> Iterator[str]:
    with new_database() as url:
        yield url


@pytest.fixture(scope="session")
def engine(db_url: str) -> Iterator[Engine]:
    eng = make_engine(db_url)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def raw_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("raw")
    generate(out)
    return out


# ------------------------------------------------------------------ ingestion harness
class Harness:
    """A seeded database + a mock vendor server whose clock and chaos the test controls."""

    def __init__(self, engine: Engine, raw_dir: Path):
        self.engine = engine
        self.now = CLOCK_FULL
        self.chaos = ChaosConfig()
        self.sleeps: list[float] = []
        self.app = create_app(raw_dir, clock=lambda: self.now, chaos=self.chaos)
        self.http = TestClient(self.app, base_url="http://vendors")
        self.client = self.make_client()

    def make_client(self, **kw) -> VendorClient:
        return VendorClient(self.http, sleep=self.sleeps.append, **kw)

    def sync(self, vendor: str, start: date, end: date):
        return sync_vendor(self.engine, self.client, org_slug=w.ORG_SLUG, vendor=vendor, start=start,
                           end=end, now=self.now)

    def sync_all(self, start: date, end: date):
        return {v: self.sync(v, start, end) for v in ("copilot", "cursor", "claude_code")}

    def facts(self, start: date | None = None, end: date | None = None) -> dict[tuple, dict]:
        """facts keyed exactly like truth_facts.jsonl rows."""
        q = text("""
            SELECT f.fact_date, v.code AS vendor, m.code AS model, e.email, e.is_unallocated,
                   f.cost_category, f.cost_usd, f.seat_days, f.activity_count, f.input_tokens,
                   f.output_tokens, f.cache_read_tokens, f.cache_write_tokens
            FROM daily_spend_facts f JOIN vendors v ON v.id = f.vendor_id JOIN models m ON m.id = f.model_id
            JOIN engineers e ON e.id = f.engineer_id
            WHERE f.fact_date BETWEEN :s AND :e""")
        out = {}
        with self.engine.connect() as c:
            for r in c.execute(q, {"s": start or date.min, "e": end or date.max}):
                who = w.UNALLOCATED if r.is_unallocated else r.email
                out[(r.fact_date.isoformat(), r.vendor, r.model, who, r.cost_category)] = {
                    "cost_usd": r.cost_usd, "seat_days": r.seat_days, "activity_count": r.activity_count,
                    "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                    "cache_read_tokens": r.cache_read_tokens, "cache_write_tokens": r.cache_write_tokens,
                }
        return out


def load_truth(raw_dir: Path, start: date | None = None, end: date | None = None,
               vendor: str | None = None) -> dict[tuple, dict]:
    out = {}
    for line in (raw_dir / "truth_facts.jsonl").read_text().splitlines():
        r = json.loads(line)
        d = date.fromisoformat(r["fact_date"])
        if (start and d < start) or (end and d > end) or (vendor and r["vendor"] != vendor):
            continue
        out[(r["fact_date"], r["vendor"], r["model"], r["engineer"], r["cost_category"])] = {
            "cost_usd": Decimal(r["cost_usd"]), "seat_days": Decimal(r["seat_days"]),
            "activity_count": r["activity_count"], "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"], "cache_read_tokens": r["cache_read_tokens"],
            "cache_write_tokens": r["cache_write_tokens"],
        }
    return out


@pytest.fixture
def harness(raw_dir: Path) -> Iterator[Harness]:
    """Fresh seeded database per test (cheap) + controllable mock vendors."""
    with new_database() as url:
        eng = make_engine(url)
        seed_reference_data(eng)
        try:
            yield Harness(eng, raw_dir)
        finally:
            eng.dispose()


HttpFactory = Callable[..., httpx.Client]


@pytest.fixture(scope="session")
def full(raw_dir: Path):
    """One database holding the complete 180-day ingestion, shared read-mostly across test modules."""
    with new_database() as url:
        eng = make_engine(url)
        seed_reference_data(eng)
        h = Harness(eng, raw_dir)
        outcomes = h.sync_all(w.WINDOW_START, w.WINDOW_END)
        yield h, outcomes
        eng.dispose()
