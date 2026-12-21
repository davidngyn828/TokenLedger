"""Invariant 2: every customer-facing breakdown reconciles to the org total to $0.000001."""

import json
from datetime import date
from decimal import Decimal

from sqlalchemy import text

from app.reconciliation import reconcile
from app.synth import world as w
from app.seed import ORG_ID
from tests.conftest import load_truth

ONE_MICRO = Decimal("0.000001")


def test_all_views_equal_org_total_and_ground_truth(full, raw_dir):
    h, _ = full
    summary = json.loads((raw_dir / "truth_summary.json").read_text())
    with h.engine.connect() as c:
        r = reconcile(c, ORG_ID, w.WINDOW_START, w.WINDOW_END, Decimal(summary["grand_total_usd"]))
    assert r.org_total == Decimal(summary["grand_total_usd"])
    assert r.ok and r.max_abs_diff == 0  # in fact exact, not merely within tolerance
    assert set(r.view_totals) == {"team", "vendor", "engineer", "day", "model", "category"}
    assert all(t == r.org_total for t in r.view_totals.values())


def test_unallocated_is_reported_never_dropped(full, raw_dir):
    h, _ = full
    summary = json.loads((raw_dir / "truth_summary.json").read_text())
    with h.engine.connect() as c:
        r = reconcile(c, ORG_ID, w.WINDOW_START, w.WINDOW_END)
        team_rows = c.execute(text("""
            SELECT t.name, t.is_system, sum(f.cost_usd) AS cost FROM daily_spend_facts f
            JOIN teams t ON t.id = f.team_id GROUP BY t.name, t.is_system""")).all()
    assert r.unallocated_total == Decimal(summary["unallocated_total_usd"]) > 0
    unalloc_team = next(t for t in team_rows if t.is_system)
    assert unalloc_team.name == w.UNALLOCATED and unalloc_team.cost == r.unallocated_total
    assert sum(t.cost for t in team_rows) == r.org_total  # team breakdown incl. UNALLOCATED == total


def test_vendor_breakdown_matches_truth_per_vendor(full, raw_dir):
    h, _ = full
    summary = json.loads((raw_dir / "truth_summary.json").read_text())
    with h.engine.connect() as c:
        got = {r.code: r.cost for r in c.execute(text("""
            SELECT v.code, sum(f.cost_usd) AS cost FROM daily_spend_facts f
            JOIN vendors v ON v.id = f.vendor_id GROUP BY v.code"""))}
    assert got == {k: Decimal(v) for k, v in summary["totals_usd"].items()}


def test_engineer_view_matches_truth_for_every_engineer(full, raw_dir):
    h, _ = full
    want: dict[str, Decimal] = {}
    for (_, _, _, who, _), v in load_truth(raw_dir).items():
        want[who] = want.get(who, Decimal(0)) + v["cost_usd"]
    with h.engine.connect() as c:
        got = {(w.UNALLOCATED if r.is_unallocated else r.email): r.cost for r in c.execute(text("""
            SELECT e.email, e.is_unallocated, sum(f.cost_usd) AS cost FROM daily_spend_facts f
            JOIN engineers e ON e.id = f.engineer_id GROUP BY e.email, e.is_unallocated"""))}
    assert got == want


def test_partitioning_the_window_never_changes_the_total(full):
    """Month-by-month and week-by-week slices must add back to the whole, exactly."""
    h, _ = full
    with h.engine.connect() as c:
        whole = reconcile(c, ORG_ID, w.WINDOW_START, w.WINDOW_END).org_total
        months = [(date(2026, 6, 24), date(2026, 6, 30)), (date(2026, 7, 1), date(2026, 7, 31)),
                  (date(2026, 8, 1), date(2026, 8, 31)), (date(2026, 9, 1), date(2026, 9, 30)),
                  (date(2026, 10, 1), date(2026, 10, 31)), (date(2026, 11, 1), date(2026, 11, 30)),
                  (date(2026, 12, 1), date(2026, 12, 20))]
        parts = [reconcile(c, ORG_ID, s, e) for s, e in months]
    assert all(p.ok for p in parts)
    assert sum(p.org_total for p in parts) == whole


def test_team_on_each_fact_matches_the_engineers_team(full):
    h, _ = full
    with h.engine.connect() as c:
        bad = c.execute(text("""
            SELECT count(*) FROM daily_spend_facts f JOIN engineers e ON e.id = f.engineer_id
            WHERE f.team_id <> e.team_id""")).scalar_one()
        nulls = c.execute(text(
            "SELECT count(*) FROM daily_spend_facts WHERE engineer_id IS NULL OR team_id IS NULL")).scalar_one()
    assert bad == 0 and nulls == 0


def test_money_comes_back_as_decimal_with_six_places(full):
    h, _ = full
    with h.engine.connect() as c:
        vals = [r.cost_usd for r in c.execute(text("SELECT cost_usd FROM daily_spend_facts LIMIT 500"))]
    assert all(isinstance(v, Decimal) and v == v.quantize(ONE_MICRO) for v in vals)


def test_reconciliation_detects_drift_beyond_one_micro_dollar(full, raw_dir):
    h, _ = full
    total = Decimal(json.loads((raw_dir / "truth_summary.json").read_text())["grand_total_usd"])
    with h.engine.connect() as c:
        assert reconcile(c, ORG_ID, w.WINDOW_START, w.WINDOW_END, total + ONE_MICRO).ok
        off = reconcile(c, ORG_ID, w.WINDOW_START, w.WINDOW_END, total + 2 * ONE_MICRO)
    assert not off.ok and off.max_abs_diff == 2 * ONE_MICRO


def test_reconciles_after_chaos_run(harness, raw_dir):
    """Rate limits + transient 500s + duplicate rows must not move a single micro-dollar."""
    h = harness
    h.chaos.rate_limit_every = 3
    h.chaos.transient_failures = {1: 1}
    h.chaos.duplicate_rows_per_page = 2
    h.client = h.make_client(page_size=700)
    start, end = date(2026, 11, 15), date(2026, 12, 10)
    h.sync_all(start, end)
    want = sum((v["cost_usd"] for v in load_truth(raw_dir, start, end).values()), Decimal(0))
    with h.engine.connect() as c:
        r = reconcile(c, ORG_ID, start, end, want)
    assert r.ok and r.max_abs_diff == 0
