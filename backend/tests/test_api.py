"""HTTP contract: data_freshness everywhere, exact money, and cross-endpoint reconciliation to ground truth."""

import json
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import make_engine
from app.detectors.runner import run_detectors
from app.forecasting import engine as fe
from app.forecasting.backtest import run_backtests
from app.main import create_app
from app.synth import world as w
from tests.conftest import CLOCK_FULL, load_truth

END = w.WINDOW_END
START30 = END - timedelta(days=29)
MONEY = re.compile(r"^-?\d+\.\d{6}$")
FRESH_KEYS = {"as_of", "overall_status", "vendors"}


@pytest.fixture(scope="module")
def env(full):
    h, _ = full
    run_detectors(h.engine, w.ORG_SLUG, now=CLOCK_FULL)
    fe.run_forecast(h.engine, w.ORG_SLUG, n_sims=100)
    run_backtests(h.engine, w.ORG_SLUG, horizons=(28, 56), scope_types=("ORG",), n_sims=60)
    return h, TestClient(create_app(h.engine, clock=lambda: CLOCK_FULL))


@pytest.fixture(scope="module")
def api(env):
    return env[1]


def truth_sum(raw_dir, start, end, match=None):
    match, rows = match or {}, load_truth(raw_dir, start, end)
    return sum((v["cost_usd"] for k, v in rows.items()
                if all(k[i] == val for i, val in match.items())), Decimal(0))


def check_money(node, path="$"):
    """Every typed *_usd field is an exact 6-decimal string, never a float."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("detail", "evidence"):
                continue  # free-form JSON; still checked for floats below
            if k.endswith("_usd") and v is not None:
                assert isinstance(v, str) and MONEY.match(v), f"{path}.{k} = {v!r}"
            check_money(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            check_money(v, f"{path}[{i}]")


def no_floats_in_free_form(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k.endswith("_usd"):
                assert not isinstance(v, float), k
            no_floats_in_free_form(v)
    elif isinstance(node, list):
        for v in node:
            no_floats_in_free_form(v)


# ------------------------------------------------------------------ invariant 4
def all_paths(api):
    eid = api.get("/overview").json()["data"]["top_engineers"][0]["engineer_id"]
    return ["/healthz", "/overview", "/forecast", "/alerts", f"/engineers/{eid}", "/health/vendors", "/reconciliation"]


def test_every_endpoint_returns_data_freshness_and_exact_money(api):
    for path in all_paths(api):
        r = api.get(path)
        assert r.status_code == 200, path
        body = r.json()
        assert set(body) == {"data", "data_freshness"}, path
        assert set(body["data_freshness"]) == FRESH_KEYS
        assert {v["vendor"] for v in body["data_freshness"]["vendors"]} == {"copilot", "cursor", "claude_code"}
        check_money(body["data"])
        no_floats_in_free_form(body["data"])


def test_errors_carry_data_freshness_too(api):
    bad = [("/engineers/" + str(uuid.uuid4()), 404), ("/engineers/not-a-uuid", 422),
           ("/overview?start=2026-12-10&end=2026-12-01", 422), ("/overview?start=garbage", 422),
           (f"/forecast?scope_type=VENDOR&scope_id={uuid.uuid4()}", 404), ("/forecast?scope_type=VENDOR", 422),
           ("/alerts?detector=NOPE", 422), (f"/alerts/{uuid.uuid4()}/acknowledge", 404), ("/nope", 404),
           ("/reconciliation?start=2026-12-10&end=2026-12-01", 422)]
    for path, status in bad:
        r = api.post(path) if "acknowledge" in path else api.get(path)
        assert r.status_code == status, (path, r.status_code, r.text[:200])
        body = r.json()
        assert set(body["data_freshness"]) == FRESH_KEYS and body["error"]["status"] == status, path


def test_even_a_dead_database_answers_with_freshness_failed():
    dead = TestClient(create_app(make_engine("postgresql://x:x@127.0.0.1:1/none"), clock=lambda: CLOCK_FULL),
                      raise_server_exceptions=False)
    r = dead.get("/overview")
    assert r.status_code == 500
    assert r.json()["data_freshness"]["overall_status"] == "FAILED"  # honest, and never omitted


# ------------------------------------------------------------------ /overview
def test_overview_default_window_totals_match_ground_truth(api, raw_dir):
    d = api.get("/overview").json()["data"]
    assert (d["window"]["start"], d["window"]["end"], d["window"]["days"]) == (START30.isoformat(), END.isoformat(), 30)
    assert Decimal(d["total_usd"]) == truth_sum(raw_dir, START30, END)
    prev = (START30 - timedelta(days=30), START30 - timedelta(days=1))
    assert Decimal(d["previous_total_usd"]) == truth_sum(raw_dir, *prev)
    assert d["breakdowns_reconcile"] is True
    unalloc = truth_sum(raw_dir, START30, END, {3: w.UNALLOCATED})
    assert Decimal(d["unallocated_usd"]) == unalloc > 0


def test_overview_breakdowns_each_sum_exactly_to_the_total(api, raw_dir):
    for q in ("", "?start=2026-08-01&end=2026-09-30", "?start=2026-12-20&end=2026-12-20"):
        d = api.get("/overview" + q).json()["data"]
        total = Decimal(d["total_usd"])
        assert sum(Decimal(v["cost_usd"]) for v in d["by_vendor"]) == total
        assert sum(Decimal(t["cost_usd"]) for t in d["by_team"]) == total
        assert sum(Decimal(p["cost_usd"]) for p in d["daily"]) == total
        assert total == truth_sum(raw_dir, date.fromisoformat(d["window"]["start"]), date.fromisoformat(d["window"]["end"]))
    team_names = {t["name"] for t in api.get("/overview").json()["data"]["by_team"]}
    assert w.UNALLOCATED in team_names  # unattributed spend is a visible row, never dropped


def test_overview_vendor_and_team_rows_match_truth(api, raw_dir):
    d = api.get("/overview?start=2026-07-01&end=2026-07-31").json()["data"]
    for v in d["by_vendor"]:
        assert Decimal(v["cost_usd"]) == truth_sum(raw_dir, date(2026, 7, 1), date(2026, 7, 31), {1: v["vendor"]})
    shares = sum(Decimal(v["share"]) for v in d["by_vendor"])
    assert abs(shares - 1) < Decimal("0.001")


def test_overview_budgets_and_top_engineers(api):
    d = api.get("/overview?top=3").json()["data"]
    assert len(d["top_engineers"]) == 3
    costs = [Decimal(e["cost_usd"]) for e in d["top_engineers"]]
    assert costs == sorted(costs, reverse=True)
    assert d["top_engineers"][0]["name"] == "Nadia Lopez"  # the runaway
    status = {b["name"]: b["status"] for b in d["budgets"]}
    assert status["Claude Code"] == "BREACHED" and status["GitHub Copilot"] == "ON_TRACK"


# ------------------------------------------------------------------ /reconciliation
def test_reconciliation_endpoint_is_exact_and_matches_overview_and_truth(api, raw_dir):
    r = api.get("/reconciliation").json()["data"]
    assert r["ok"] is True and r["max_abs_diff_usd"] == "0.000000" and r["tolerance_usd"] == "0.000001"
    assert {v["name"] for v in r["views"]} == {"team", "vendor", "engineer", "day", "model", "category"}
    assert all(v["total_usd"] == r["org_total_usd"] and v["diff_usd"] == "0.000000" for v in r["views"])
    summary = json.loads((raw_dir / "truth_summary.json").read_text())
    assert r["org_total_usd"] == f"{Decimal(summary['grand_total_usd']):.6f}"
    assert r["unallocated_usd"] == f"{Decimal(summary['unallocated_total_usd']):.6f}"
    o = api.get(f"/overview?start={r['window']['start']}&end={r['window']['end']}").json()["data"]
    assert o["total_usd"] == r["org_total_usd"]


def test_reconciliation_subwindow_matches_truth(api, raw_dir):
    r = api.get("/reconciliation?start=2026-11-15&end=2026-11-30").json()["data"]
    assert Decimal(r["org_total_usd"]) == truth_sum(raw_dir, date(2026, 11, 15), date(2026, 11, 30)) and r["ok"]


# ------------------------------------------------------------------ /forecast
def test_forecast_monthly_fan_chart_shape(api):
    d = api.get("/forecast").json()["data"]
    assert d["scope_type"] == "ORG" and d["granularity"] == "MONTH" and d["as_of_date"] == END.isoformat()
    assert [s["component"] for s in d["series"]] == ["SEAT_BASELINE", "TOTAL", "VARIABLE"]
    for s in d["series"]:
        assert len(s["points"]) == 12
        assert [p["period"] for p in s["points"]][0] == "2027-01-01" and s["points"][-1]["period"] == "2027-12-01"
        for p in s["points"]:
            assert Decimal(p["p10_usd"]) <= Decimal(p["p50_usd"]) <= Decimal(p["p90_usd"])
    months = {h["month"]: h for h in d["history"]}
    assert months["2026-06-01"]["complete"] is False  # data window starts Jun 24
    assert months["2026-11-01"]["complete"] is True and months["2026-12-01"]["complete"] is False


def test_forecast_reports_its_own_backtest_honestly(api):
    d = api.get("/forecast").json()["data"]
    assert sorted(b["horizon_days"] for b in d["backtests"]) == [28, 56]
    for b in d["backtests"]:
        assert Decimal(b["nominal_coverage"]) == Decimal("0.8") and 0 < Decimal(b["wape"]) < 1
        assert b["naive_wape"] is not None  # the benchmark ships with the claim


def test_forecast_daily_and_vendor_scopes(api, env):
    h, _ = env
    daily = api.get("/forecast?granularity=DAY").json()["data"]
    assert len(daily["series"][0]["points"]) == len(fe.horizon(END)[0])
    with h.engine.connect() as c:
        vid = c.execute(text("SELECT id FROM vendors WHERE code = 'copilot'")).scalar_one()
    v = api.get(f"/forecast?scope_type=VENDOR&scope_id={vid}").json()["data"]
    assert v["scope_name"] == "GitHub Copilot" and v["backtests"] == []  # only ORG was backtested in this fixture


# ------------------------------------------------------------------ /alerts
def test_alerts_feed_is_ranked_and_filtered(api, raw_dir):
    d = api.get("/alerts").json()["data"]
    sev = [a["severity"] for a in d["alerts"]]
    assert sev == sorted(sev, key=["CRITICAL", "WARNING", "INFO"].index)
    assert "RESOLVED" not in d["by_status"] and {a["detector"] for a in d["alerts"]} == {
        "SPEND_SPIKE", "BUDGET_RISK", "POOL_EXHAUSTION", "IDLE_SEATS"}
    assert Decimal(d["open_impact_usd"]) == sum(Decimal(a["estimated_impact_usd"] or 0) for a in d["alerts"])
    resolved = api.get("/alerts?status=RESOLVED").json()["data"]["alerts"]
    assert [a["detail"]["cycle"] for a in resolved] == ["2026-11"]  # the November pool exhaustion
    idle = api.get("/alerts?detector=IDLE_SEATS&status=ALL").json()["data"]["alerts"]
    assert {a["vendor"] for a in idle} == {"copilot", "cursor"}
    assert len(api.get("/alerts?limit=2").json()["data"]["alerts"]) == 2


def test_acknowledge_flow_survives_a_detector_rerun(api, env):
    h, _ = env
    spike = api.get("/alerts?detector=SPEND_SPIKE").json()["data"]["alerts"][0]
    r = api.post(f"/alerts/{spike['id']}/acknowledge")
    assert r.status_code == 200 and r.json()["data"]["status"] == "ACKNOWLEDGED"
    assert api.post(f"/alerts/{spike['id']}/acknowledge").status_code == 200  # idempotent
    run_detectors(h.engine, w.ORG_SLUG, now=CLOCK_FULL + timedelta(hours=1))
    again = api.get("/alerts?detector=SPEND_SPIKE").json()["data"]["alerts"][0]
    assert again["id"] == spike["id"] and again["status"] == "ACKNOWLEDGED"  # a human decision sticks
    resolved = api.get("/alerts?status=RESOLVED").json()["data"]["alerts"][0]
    assert api.post(f"/alerts/{resolved['id']}/acknowledge").status_code == 409


# ------------------------------------------------------------------ /engineers/{id}
def eng_id(api, name):
    d = api.get("/overview?top=50").json()["data"]
    return next(e["engineer_id"] for e in d["top_engineers"] if e["name"] == name)


def test_engineer_view_for_the_runaway(api, raw_dir):
    d = api.get(f"/engineers/{eng_id(api, 'Nadia Lopez')}").json()["data"]
    assert d["email"] == "nadia.lopez@acme.example" and d["team"] == "Platform"
    assert (d["window"]["start"], d["window"]["end"]) == (START30.isoformat(), END.isoformat())
    total = Decimal(d["total_usd"])
    assert total == truth_sum(raw_dir, START30, END, {3: d["email"]})
    assert sum(Decimal(x["cost_usd"]) for x in d["by_model"]) == total == sum(Decimal(x["cost_usd"]) for x in d["daily"])
    assert len(d["daily"]) == 30 and d["by_model"][0]["model"] == "claude-opus-5-5"
    assert [g["rule_id"] for g in d["guidance"]] == ["SPIKE_RECENT", "TOP_SPENDER"]
    assert d["guidance"][0]["priority"] == "HIGH" and "max-turns" in d["guidance"][0]["message"]
    assert Decimal(d["potential_savings_usd_per_30d"]) == sum(Decimal(g["est_savings_usd_per_30d"]) for g in d["guidance"])
    assert any(a["detector"] == "SPEND_SPIKE" for a in d["alerts"])


def test_engineer_views_sum_to_the_overview_total(api, env, raw_dir):
    h, _ = env
    with h.engine.connect() as c:
        ids = [r.id for r in c.execute(text("SELECT id FROM engineers"))]
    got = sum((Decimal(api.get(f"/engineers/{i}").json()["data"]["total_usd"]) for i in ids), Decimal(0))
    assert got == Decimal(api.get("/overview").json()["data"]["total_usd"])  # 61 views, one total, exact


def test_unallocated_engineer_is_viewable_and_flagged(api, env):
    h, _ = env
    with h.engine.connect() as c:
        uid_ = c.execute(text("SELECT id FROM engineers WHERE is_unallocated")).scalar_one()
    d = api.get(f"/engineers/{uid_}").json()["data"]
    assert d["is_unallocated"] and Decimal(d["total_usd"]) > 0
    assert any(g["rule_id"] == "IDLE_SEAT" for g in d["guidance"])  # the departed user's Cursor seat


# ------------------------------------------------------------------ /health/vendors
def test_vendor_health_lists_runs_and_statuses(api):
    d = api.get("/health/vendors?runs=2").json()["data"]
    by = {v["vendor"]: v for v in d["vendors"]}
    assert set(by) == {"copilot", "cursor", "claude_code"}
    assert by["claude_code"]["billing_timezone"] == "America/Los_Angeles"
    for v in by.values():
        assert v["status"] == "HEALTHY" and Decimal(v["lag_hours"]) == v["expected_lag_hours"]
        assert 1 <= len(v["recent_runs"]) <= 2 and v["recent_runs"][0]["status"] == "SUCCEEDED"


def test_api_reports_a_failing_vendor_honestly(harness):
    from datetime import datetime, UTC
    h = harness
    h.now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
    recent = (date(2026, 12, 10), END)
    h.sync_all(*recent)
    h.chaos.outage_vendors = {"cursor"}
    h.client = h.make_client(max_attempts=1)
    for _ in range(3):
        h.now += timedelta(hours=1)
        h.sync("cursor", *recent)
    api = TestClient(create_app(h.engine, clock=lambda: h.now))
    health = api.get("/health/vendors").json()
    status = {v["vendor"]: v["status"] for v in health["data"]["vendors"]}
    assert status["cursor"] == "FAILED" and status["copilot"] == "HEALTHY"
    assert health["data_freshness"]["overall_status"] == "FAILED"
    overview = api.get("/overview").json()
    assert overview["data_freshness"]["overall_status"] == "FAILED"  # numbers still served, with the caveat attached
    cursor_runs = next(v for v in health["data"]["vendors"] if v["vendor"] == "cursor")["recent_runs"]
    assert [r["status"] for r in cursor_runs[:3]] == ["FAILED"] * 3 and "503" in cursor_runs[0]["error_message"]
