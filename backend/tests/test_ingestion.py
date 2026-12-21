"""Ingestion correctness against ground truth, idempotency, timezone handling and chaos."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.normalize import IngestError, Reference, normalize
from app.synth import world as w
from tests.conftest import CLOCK_FULL, Harness, load_truth

WIN = (date(2026, 11, 28), date(2026, 12, 8))  # spans Nov DST aftermath, the Opus runaway, month edge
ALL = (w.WINDOW_START, w.WINDOW_END)


def assert_matches_truth(h: Harness, raw_dir, start, end, vendor=None):
    got, want = h.facts(start, end), load_truth(raw_dir, start, end)
    if vendor:
        got = {k: v for k, v in got.items() if k[1] == vendor}
        want = {k: v for k, v in want.items() if k[1] == vendor}
    assert got.keys() == want.keys()
    bad = {k: (got[k], want[k]) for k in want if got[k] != want[k]}
    assert not bad, f"{len(bad)} grains differ, e.g. {next(iter(bad.items()))}"


# ------------------------------------------------------------------ full 180-day happy path
def test_full_window_matches_ground_truth_exactly(full, raw_dir):
    h, outcomes = full
    assert all(o.status == "SUCCEEDED" for o in outcomes.values())
    assert_matches_truth(h, raw_dir, *ALL)


def test_reingesting_everything_is_idempotent(full, raw_dir):
    h, _ = full
    before = h.facts()
    with h.engine.connect() as c:
        n_before = c.execute(text("SELECT count(*) FROM daily_spend_facts")).scalar_one()
    h.sync_all(*ALL)
    h.sync_all(*ALL)
    with h.engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM daily_spend_facts")).scalar_one() == n_before
    assert h.facts() == before


def test_overlapping_windows_do_not_double_count(full, raw_dir):
    h, _ = full
    h.sync_all(date(2026, 8, 1), date(2026, 9, 15))
    h.sync_all(date(2026, 9, 1), date(2026, 10, 15))
    assert_matches_truth(h, raw_dir, *ALL)


def test_unattributed_usage_lands_on_unallocated(full):
    h, _ = full
    with h.engine.connect() as c:
        rows = c.execute(text("""
            SELECT v.code, sum(f.cost_usd) AS cost, bool_and(f.attribution_status = 'UNALLOCATED') AS flagged,
                   array_agg(DISTINCT i) FILTER (WHERE i IS NOT NULL) AS ids
            FROM daily_spend_facts f JOIN vendors v ON v.id = f.vendor_id JOIN engineers e ON e.id = f.engineer_id
            LEFT JOIN LATERAL unnest(f.raw_identities) i ON true
            WHERE e.is_unallocated GROUP BY v.code ORDER BY v.code""")).all()
    by = {r.code: r for r in rows}
    assert set(by) == {"claude_code", "copilot", "cursor"}
    assert all(r.flagged for r in rows)
    assert set(by["copilot"].ids) == set(w.COPILOT_UNMAPPED_LOGINS)
    assert set(by["cursor"].ids) == set(w.CURSOR_UNMAPPED_EMAILS)
    assert set(by["claude_code"].ids) == set(w.CLAUDE_UNMAPPED_KEYS)


def test_pricing_change_uses_version_in_force_on_each_fact_date(full):
    h, _ = full
    with h.engine.connect() as c:
        rows = c.execute(text("""
            SELECT f.fact_date < :chg AS before, p.input_per_mtok_usd AS price, count(*) AS n
            FROM daily_spend_facts f JOIN models m ON m.id = f.model_id
            JOIN model_pricing_versions p ON p.id = f.pricing_version_id
            WHERE m.code = 'claude-opus-5-5' GROUP BY 1, 2"""), {"chg": w.PRICING_CHANGE_DATE}).all()
    assert {(r.before, r.price) for r in rows} == {(True, Decimal("15.000000")), (False, Decimal("5.000000"))}


def test_idle_seats_are_visible_as_seat_cost_without_activity(full):
    h, _ = full
    with h.engine.connect() as c:
        n = c.execute(text("""
            SELECT count(*) FROM (
              SELECT f.engineer_id FROM daily_spend_facts f JOIN models m ON m.id = f.model_id
              WHERE m.code = 'copilot-business-seat' AND f.fact_date > :cut
              GROUP BY f.engineer_id HAVING sum(f.activity_count) = 0 AND sum(f.cost_usd) > 0
                 AND bool_and(NOT EXISTS (SELECT 1 FROM engineers e WHERE e.id = f.engineer_id AND e.is_unallocated))
            ) s"""), {"cut": w.WINDOW_END - timedelta(days=30)}).scalar_one()
    assert n == 12


# ------------------------------------------------------------------ timezone handling
def _ref():
    unalloc = ("u", "ut")
    return Reference("org", "vendor", None, {}, [], {}, {}, unalloc)


def test_la_evening_bucket_lands_on_next_utc_date_across_dst():
    """17:00 PST (-08:00) on Nov 2 is 01:00 UTC Nov 3; 17:00 PDT (-07:00) on Oct 30 is 00:00 UTC Oct 31."""
    from app.normalize import PriceVersion
    ref = _ref()
    ref.prices = [PriceVersion("p", "claude-sonnet-5-5", date(2026, 1, 1), None, None,
                               Decimal("3"), Decimal("15"), Decimal("0.3"), Decimal("3.75"))]
    def row(ts, la_date):
        return {"bucket_start": ts, "billing_date": la_date, "billing_timezone": "America/Los_Angeles",
                "user_email": None, "api_key_id": "k", "model": "claude-sonnet-5-5", "input_tokens": 1_000_000,
                "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0, "request_count": 1}
    facts = normalize("claude_code", [row("2026-11-02T17:00:00-08:00", "2026-11-02"),
                                      row("2026-10-30T17:00:00-07:00", "2026-10-30"),
                                      row("2026-11-01T01:00:00-07:00", "2026-11-01")],
                      ref, date(2026, 10, 1), date(2026, 12, 1))
    assert sorted(f.fact_date.isoformat() for f in facts) == ["2026-10-31", "2026-11-01", "2026-11-03"]
    assert all(f.cost_usd == Decimal("3.000000") for f in facts)


def test_unpriced_usage_is_refused_not_zero_costed():
    ref = _ref()
    row = {"report_date": "2026-07-01", "seat_id": "s", "login": "x", "suggestions_count": 1,
           "acceptances_count": 0, "chat_turns": 0}
    with pytest.raises(IngestError, match="no unique price"):
        normalize("copilot", [row], ref, date(2026, 7, 1), date(2026, 7, 1))


# ------------------------------------------------------------------ vendor chaos
def test_rate_limits_are_honoured_and_data_is_unchanged(harness, raw_dir):
    h = harness
    h.chaos.rate_limit_every = 3
    h.chaos.retry_after_seconds = 7
    out = h.sync_all(*WIN)
    assert all(o.status == "SUCCEEDED" for o in out.values())
    assert sum(o.fetch.rate_limit_hits for o in out.values()) > 0
    assert 7.0 in h.sleeps  # slept exactly what Retry-After asked for
    assert_matches_truth(h, raw_dir, *WIN)


def test_transient_500s_are_retried_with_backoff(harness, raw_dir):
    h = harness
    h.chaos.transient_failures = {0: 2}
    out = h.sync("claude_code", *WIN)
    assert out.status == "SUCCEEDED" and out.fetch.retries == 2
    assert h.sleeps[:2] == [0.5, 1.0]
    assert_matches_truth(h, raw_dir, *WIN, vendor="claude_code")


def test_duplicate_rows_from_flaky_paging_are_dropped(harness, raw_dir):
    h = harness
    h.chaos.duplicate_rows_per_page = 3
    h.client = h.make_client(page_size=500)
    out = h.sync_all(*WIN)
    assert all(o.status == "SUCCEEDED" for o in out.values())
    assert sum(len(o.fetch.records) for o in out.values()) > 0
    assert_matches_truth(h, raw_dir, *WIN)


def test_partial_pagination_failure_commits_only_provably_complete_days_then_heals(harness, raw_dir):
    h = harness
    h.chaos.permanent_failed_pages = {2}
    h.client = h.make_client(page_size=800, max_attempts=2)
    out = h.sync("claude_code", *WIN)
    assert out.status == "PARTIAL" and out.fetch.pages_failed == 1
    assert out.committed_to is not None and out.committed_to < WIN[1]
    # every committed day is exactly right: no half-written day leaked in
    assert_matches_truth(h, raw_dir, WIN[0], out.committed_to, vendor="claude_code")
    assert not [k for k in h.facts() if k[0] > out.committed_to.isoformat()]
    # failure over: re-run the same window, it heals fully
    h.chaos.permanent_failed_pages = set()
    healed = h.sync("claude_code", *WIN)
    assert healed.status == "SUCCEEDED"
    assert_matches_truth(h, raw_dir, *WIN, vendor="claude_code")


def test_partial_failure_never_overwrites_existing_good_days(harness, raw_dir):
    h = harness
    h.sync("claude_code", *WIN)  # good data first
    good = h.facts(*WIN)
    h.chaos.permanent_failed_pages = {1}
    h.client = h.make_client(page_size=800, max_attempts=2)
    out = h.sync("claude_code", *WIN)
    assert out.status in ("PARTIAL", "FAILED")
    assert out.fetch.pages_failed == 1
    # days before the break may be rewritten, but only with identical (proven complete) values;
    # days after it are never touched
    assert h.facts(*WIN) == good


def test_48h_reporting_lag_limits_commit_to_complete_days(harness, raw_dir):
    h = harness
    h.now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)  # copilot is 48h behind -> complete through Dec 18
    out = h.sync_all(date(2026, 12, 10), w.WINDOW_END)
    assert out["copilot"].committed_to == date(2026, 12, 18)
    assert out["cursor"].committed_to == date(2026, 12, 19)  # 24h lag
    assert out["claude_code"].committed_to == date(2026, 12, 19)  # 12h lag: Dec 20 only half published
    assert all(o.status == "SUCCEEDED" for o in out.values())  # lag is not a failure
    for vendor, last in (("copilot", date(2026, 12, 18)), ("cursor", date(2026, 12, 19)),
                         ("claude_code", date(2026, 12, 19))):
        assert_matches_truth(h, raw_dir, date(2026, 12, 10), last, vendor=vendor)
        assert max(k[0] for k in h.facts() if k[1] == vendor) <= last.isoformat()
    # the next day's sync fills the gap without touching what was already right
    h.now = CLOCK_FULL
    h.sync_all(date(2026, 12, 10), w.WINDOW_END)
    assert_matches_truth(h, raw_dir, date(2026, 12, 10), w.WINDOW_END)


def test_client_errors_are_not_retried(harness):
    res = harness.client.fetch("nope", *WIN)
    assert not res.complete and res.retries == 0 and res.pages_failed == 1 and "404" in res.error
    assert harness.sleeps == []
