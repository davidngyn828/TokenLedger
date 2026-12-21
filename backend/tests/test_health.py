"""Honest vendor health: HEALTHY / DEGRADED / STALE / FAILED derived from sync_runs."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.health import classify, get_data_freshness
from app.synth import world as w
from tests.conftest import CLOCK_FULL

RECENT = (date(2026, 12, 10), w.WINDOW_END)


def status_of(h, vendor: str):
    with h.engine.connect() as c:
        fresh = get_data_freshness(c, h.now)
    return next(v for v in fresh.vendors if v.vendor == vendor), fresh


# ---- pure classification table
@pytest.mark.parametrize("statuses,lag,expected", [
    ([], None, "STALE"),  # never synced
    (["SUCCEEDED"], Decimal(40), "HEALTHY"),
    (["SUCCEEDED"], Decimal(60), "HEALTHY"),  # at expected(48)+stale(24)=72 boundary is still fine
    (["SUCCEEDED"], Decimal(73), "STALE"),
    (["PARTIAL", "SUCCEEDED"], Decimal(10), "DEGRADED"),
    (["FAILED", "SUCCEEDED"], Decimal(10), "DEGRADED"),
    (["FAILED", "FAILED", "SUCCEEDED"], Decimal(10), "DEGRADED"),  # 2 < threshold 3
    (["FAILED", "FAILED", "FAILED", "SUCCEEDED"], Decimal(10), "FAILED"),
    (["FAILED", "FAILED", "FAILED"], None, "FAILED"),  # failure outranks never-synced
    (["FAILED", "FAILED", "PARTIAL"], Decimal(10), "DEGRADED"),  # chain broken by a non-failure
])
def test_classify(statuses, lag, expected):
    assert classify(statuses, lag, expected_lag=48, stale_after=24, failed_after=3) == expected


# ---- against real sync_runs
def test_never_synced_vendors_are_stale_not_healthy(harness):
    v, fresh = status_of(harness, "copilot")
    assert v.status == "STALE" and v.data_through is None and fresh.overall_status == "STALE"


def test_healthy_after_sync_and_lag_is_measured_from_vendor_watermark(harness):
    h = harness
    h.sync_all(*RECENT)
    cp, fresh = status_of(h, "copilot")
    assert cp.status == "HEALTHY" and fresh.overall_status == "HEALTHY"
    assert cp.lag_hours == Decimal("48.00")  # copilot reports 48h behind, and says so
    assert status_of(h, "claude_code")[0].lag_hours == Decimal("12.00")


def test_goes_stale_when_syncs_stop(harness):
    h = harness
    h.sync_all(*RECENT)
    h.now = CLOCK_FULL + timedelta(hours=100)
    v, fresh = status_of(h, "claude_code")
    assert v.status == "STALE" and fresh.overall_status == "STALE"


def test_partial_run_is_degraded_and_keeps_best_known_watermark(harness):
    h = harness
    h.now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
    h.sync("claude_code", *RECENT)
    good_through = status_of(h, "claude_code")[0].data_through
    h.now += timedelta(hours=2)
    h.chaos.permanent_failed_pages = {1}
    h.client = h.make_client(page_size=700, max_attempts=2)
    out = h.sync("claude_code", *RECENT)
    assert out.status == "PARTIAL"
    v, _ = status_of(h, "claude_code")
    assert v.status == "DEGRADED"
    assert v.data_through == good_through  # a partial run never moves the watermark backwards


def test_three_consecutive_failures_mark_vendor_failed(harness):
    h = harness
    h.sync("cursor", *RECENT)
    h.chaos.outage_vendors = {"cursor"}
    h.client = h.make_client(max_attempts=1)
    states = []
    for i in range(3):
        h.now += timedelta(hours=1)
        assert h.sync("cursor", *RECENT).status == "FAILED"
        states.append(status_of(h, "cursor")[0].status)
    assert states == ["DEGRADED", "DEGRADED", "FAILED"]
    with h.engine.connect() as c:
        err = c.execute(text("SELECT error_message FROM sync_runs WHERE status = 'FAILED' LIMIT 1")).scalar_one()
    assert "503" in err
    # recovery: one good run clears it
    h.chaos.outage_vendors = set()
    h.now += timedelta(hours=1)
    h.client = h.make_client()
    assert h.sync("cursor", *RECENT).status == "SUCCEEDED"
    assert status_of(h, "cursor")[0].status == "HEALTHY"


def test_every_api_response_carries_data_freshness(harness, monkeypatch):
    from app.config import get_settings
    from app.main import app
    monkeypatch.setenv("TOKENLEDGER_DATABASE_URL", str(harness.engine.url.render_as_string(hide_password=False))
                       .replace("postgresql+psycopg://", "postgresql://"))
    get_settings.cache_clear()
    try:
        with TestClient(app) as api:
            body = api.get("/healthz").json()
    finally:
        get_settings.cache_clear()
    assert body["data_freshness"]["overall_status"] in ("HEALTHY", "DEGRADED", "STALE", "FAILED")
    assert {v["vendor"] for v in body["data_freshness"]["vendors"]} == {"copilot", "cursor", "claude_code"}
