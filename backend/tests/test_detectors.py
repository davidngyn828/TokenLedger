"""The four detectors against the injected anomalies, plus idempotent alert storage."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.detectors import budget_risk, idle_seats, pool_exhaustion, spend_spike
from app.detectors.common import Alert, q6
from app.detectors.runner import run_detectors
from app.detectors.store import save_alerts
from app.seed import ORG_ID
from app.synth import world as w
from tests.conftest import CLOCK_FULL

AS_OF = w.WINDOW_END


def truth_summary(raw_dir):
    return json.loads((raw_dir / "truth_summary.json").read_text())


@pytest.fixture(scope="module")
def alerts(full):
    h, _ = full
    with h.engine.connect() as c:
        return {name: mod.detect(c, ORG_ID, AS_OF) for name, mod in
                (("spike", spend_spike), ("budget", budget_risk), ("pool", pool_exhaustion), ("idle", idle_seats))}


# ------------------------------------------------------------------ SPEND_SPIKE
def test_spike_finds_the_runaway_engineer_and_nobody_else(alerts, raw_dir):
    spikes = alerts["spike"]
    truth = truth_summary(raw_dir)["anomalies"]["runaway_opus"]
    assert len(spikes) == 1  # no false positives across 61 engineers x 180 days
    a = spikes[0]
    assert a.detail["engineer_email"] == truth["engineer"]
    assert a.period_start == date.fromisoformat(truth["utc_dates"][0])
    assert a.period_end >= date.fromisoformat(truth["la_dates"][-1])
    assert abs(a.impact - Decimal(truth["extra_cost_usd"])) / Decimal(truth["extra_cost_usd"]) < Decimal("0.05")
    assert a.severity == "CRITICAL" and a.status == "OPEN"
    assert a.detail["multiple_of_baseline"] > 50
    assert a.detail["top_models"][0]["model"] == "claude-opus-5-5"


# ------------------------------------------------------------------ IDLE_SEATS
def test_idle_seats_match_the_twelve_injected_copilot_seats(alerts, raw_dir):
    idle = {a.detail["vendor"]: a for a in alerts["idle"]}
    truth = truth_summary(raw_dir)["anomalies"]["idle_copilot_seats"]
    cp = idle["copilot"]
    assert sorted(s["email"] for s in cp.detail["seats"]) == truth["emails"]
    assert cp.detail["seat_count"] == 12 and cp.impact == Decimal("228.000000")  # 12 x $19/month
    assert cp.detail["annualized_waste_usd"] == Decimal("2736.000000") and cp.severity == "WARNING"
    never = {s["email"] for s in cp.detail["seats"] if s["never_used"]}
    assert never == set(truth["never_activated"])
    assert all(s["idle_days"] >= 30 for s in cp.detail["seats"])
    assert all(not s["unallocated"] for s in cp.detail["seats"])


def test_departed_employees_cursor_seat_is_reported_as_unallocated_waste(alerts):
    cursor = next(a for a in alerts["idle"] if a.detail["vendor"] == "cursor")
    (seat,) = cursor.detail["seats"]
    assert seat["unallocated"] and seat["never_used"] and cursor.impact == Decimal("40.000000")


# ------------------------------------------------------------------ POOL_EXHAUSTION
def test_pool_exhaustion_matches_the_november_event(alerts, raw_dir):
    cycles = truth_summary(raw_dir)["anomalies"]["cursor_pool_cycles"]
    exhausted = [a for a in alerts["pool"] if a.detail["state"] == "EXHAUSTED"]
    assert len(exhausted) == 1
    a, nov = exhausted[0], cycles["2026-11"]
    assert a.detail["cycle"] == "2026-11" and a.detail["exhausted_on"] == date.fromisoformat(nov["first_overage_date"])
    assert a.detail["overage_requests"] == nov["chargeable_requests"]
    assert a.impact == Decimal(nov["chargeable_requests"]) * Decimal("0.04")  # exactly what was billed
    assert a.status == "RESOLVED"  # the cycle is over
    assert a.detail["pool_requests"] == nov["pool_requests"]


def test_current_cycle_pool_is_flagged_at_risk_before_it_runs_out(alerts):
    risk = [a for a in alerts["pool"] if a.detail["state"] == "AT_RISK"]
    assert len(risk) == 1 and risk[0].status == "OPEN" and risk[0].detail["cycle"] == "2026-12"
    assert risk[0].dedupe_key.endswith("2026-12")


# ------------------------------------------------------------------ BUDGET_RISK
@pytest.mark.parametrize("budget,mtd,projected,want", [
    ("100", "100", "100", "BREACHED"), ("100", "120", "150", "BREACHED"),
    ("100", "60", "100", "PROJECTED_OVER"), ("100", "60", "99.999999", "NEAR_LIMIT"),
    ("100", "60", "90", "NEAR_LIMIT"), ("100", "60", "89.999999", "ON_TRACK"),
])
def test_budget_status_boundaries(budget, mtd, projected, want):
    assert budget_risk._status(Decimal(budget), Decimal(mtd), Decimal(projected)) == want


def test_budget_projection_is_mtd_plus_run_rate_exactly(full):
    h, _ = full
    with h.engine.connect() as c:
        by = {(p.scope_type, p.name): p for p in budget_risk.projections(c, ORG_ID, AS_OF)}
        for p in by.values():
            col = "vendor_id" if p.vendor_id else "team_id"
            mtd = c.execute(text(f"""SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts WHERE {col} = :s
                AND fact_date BETWEEN '2026-12-01' AND :a"""), {"s": p.scope_id, "a": AS_OF}).scalar_one()
            recent = c.execute(text(f"""SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts WHERE {col} = :s
                AND fact_date > :r AND fact_date <= :a"""), {"s": p.scope_id, "r": AS_OF - timedelta(days=14),
                                                              "a": AS_OF}).scalar_one()
            assert p.mtd == mtd and p.projected == q6(mtd + q6(recent / 14) * 11)  # Dec 20 -> 11 days left
    assert by[("VENDOR", "Claude Code")].status == "BREACHED"
    assert by[("VENDOR", "GitHub Copilot")].status == "ON_TRACK"
    assert by[("TEAM", "Platform")].status == "BREACHED"  # the runaway engineer's team


def test_budget_alert_impact_is_the_projected_overrun(alerts):
    a = next(a for a in alerts["budget"] if "Claude Code" in a.title)
    assert a.severity == "CRITICAL" and a.impact == q6(a.detail["projected_usd"] - a.detail["budget_usd"])
    assert a.dedupe_key.endswith(":2026-12")


def test_every_alert_has_decimal_impact_and_json_safe_detail(alerts):
    for group in alerts.values():
        for a in group:
            assert a.impact is None or (isinstance(a.impact, Decimal) and a.impact == q6(a.impact) and a.impact >= 0)
            assert a.period_end >= a.period_start and a.severity in ("INFO", "WARNING", "CRITICAL")


# ------------------------------------------------------------------ persistence
def test_running_detectors_twice_is_idempotent(full):
    h, _ = full
    run_detectors(h.engine, w.ORG_SLUG, now=CLOCK_FULL)
    with h.engine.connect() as c:
        first = c.execute(text("SELECT id, dedupe_key, status FROM alerts ORDER BY dedupe_key")).all()
    run_detectors(h.engine, w.ORG_SLUG, now=CLOCK_FULL + timedelta(hours=6))
    with h.engine.connect() as c:
        second = c.execute(text("SELECT id, dedupe_key, status, last_detected_at, first_detected_at FROM alerts ORDER BY dedupe_key")).all()
    assert [tuple(r)[:3] for r in first] == [tuple(r)[:3] for r in second]  # same rows, same ids, same states
    assert all(r.last_detected_at == CLOCK_FULL + timedelta(hours=6) for r in second)
    assert all(r.first_detected_at == CLOCK_FULL for r in second)


def _alert(key: str, sev="WARNING", status="OPEN", detector="IDLE_SEATS") -> Alert:
    return Alert(detector, sev, status, key, f"title {key}", date(2026, 12, 1), date(2026, 12, 20),
                 detail={"amount_usd": Decimal("1.500000")}, impact=Decimal("1.5"))


def _states(engine):
    with engine.connect() as c:
        return {r.dedupe_key: r.status for r in c.execute(text("SELECT dedupe_key, status FROM alerts"))}


def test_alert_state_machine(harness):
    h = harness
    t = lambda hours: CLOCK_FULL + timedelta(hours=hours)  # noqa: E731
    run = lambda alerts, hours: save_alerts(h.engine, ORG_ID, alerts, ["IDLE_SEATS"], t(hours))  # noqa: E731

    run([_alert("a"), _alert("b")], 0)
    assert _states(h.engine) == {"a": "OPEN", "b": "OPEN"}

    with h.engine.begin() as c:  # a human acknowledges b
        c.execute(text("UPDATE alerts SET status = 'ACKNOWLEDGED' WHERE dedupe_key = 'b'"))
    run([_alert("a"), _alert("b")], 1)
    assert _states(h.engine) == {"a": "OPEN", "b": "ACKNOWLEDGED"}  # a re-run never overrides a human

    run([_alert("a")], 2)  # b stopped firing -> auto-resolved, even though acknowledged
    assert _states(h.engine) == {"a": "OPEN", "b": "RESOLVED"}
    with h.engine.connect() as c:
        assert c.execute(text("SELECT resolved_at FROM alerts WHERE dedupe_key = 'b'")).scalar_one() == t(2)

    run([_alert("a"), _alert("b")], 3)  # b is back -> reopened
    assert _states(h.engine) == {"a": "OPEN", "b": "OPEN"}
    with h.engine.connect() as c:
        assert c.execute(text("SELECT resolved_at FROM alerts WHERE dedupe_key = 'b'")).scalar_one() is None
        n = c.execute(text("SELECT count(*) FROM alerts")).scalar_one()
    assert n == 2  # never duplicated


def test_only_detectors_that_ran_get_auto_resolved(harness):
    h = harness
    save_alerts(h.engine, ORG_ID, [_alert("idle1"), _alert("pool1", detector="POOL_EXHAUSTION")],
                ["IDLE_SEATS", "POOL_EXHAUSTION"], CLOCK_FULL)
    save_alerts(h.engine, ORG_ID, [], ["IDLE_SEATS"], CLOCK_FULL + timedelta(hours=1))
    assert _states(h.engine) == {"idle1": "RESOLVED", "pool1": "OPEN"}


def test_detector_resolved_hint_wins_and_detail_money_stays_a_string(harness):
    h = harness
    save_alerts(h.engine, ORG_ID, [_alert("old", status="RESOLVED")], ["IDLE_SEATS"], CLOCK_FULL)
    with h.engine.connect() as c:
        row = c.execute(text("SELECT status, resolved_at, detail, estimated_impact_usd FROM alerts")).one()
    assert row.status == "RESOLVED" and row.resolved_at == CLOCK_FULL
    assert row.detail == {"amount_usd": "1.500000"} and row.estimated_impact_usd == Decimal("1.500000")
