"""The six customer-facing endpoints. Every spend number comes from daily_spend_facts; every response is
wrapped by Ctx.ok(), which attaches data_freshness."""

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text

from app.api import models as m
from app.api.deps import Ctx, get_ctx
from app.detectors import budget_risk
from app.detectors.common import SIX
from app.guidance import build_profile, evaluate, total_savings
from app.health import get_data_freshness
from app.reconciliation import TOLERANCE, reconcile
from app.schemas import Envelope

router = APIRouter()
FOUR = Decimal("0.0001")


def _share(part: Decimal, whole: Decimal) -> Decimal:
    return (part / whole).quantize(FOUR) if whole else Decimal(0).quantize(FOUR)


def _window(start: date, end: date) -> m.Window:
    return m.Window(start=start, end=end, days=(end - start).days + 1)


# ------------------------------------------------------------------ /overview
@router.get("/overview", response_model=Envelope[m.Overview])
def overview(start: date | None = None, end: date | None = None, top: int = Query(10, ge=1, le=200),
             ctx: Ctx = Depends(get_ctx)):
    start, end = ctx.window(start, end)
    days = (end - start).days + 1
    p_end, p_start = start - timedelta(days=1), start - timedelta(days=days)
    q = {"o": ctx.org_id, "s": start, "e": end}

    def total(s: date, e: date) -> Decimal:
        return ctx.conn.execute(text("""SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts
            WHERE org_id = :o AND fact_date BETWEEN :s AND :e"""), {"o": ctx.org_id, "s": s, "e": e}).scalar_one()

    grand, prev = total(start, end), total(p_start, p_end)
    by_vendor = [m.VendorSpend(vendor=r.code, name=r.display_name, cost_usd=r.cost, share=_share(r.cost, grand))
                 for r in ctx.conn.execute(text("""
        SELECT v.code, v.display_name, sum(f.cost_usd) AS cost FROM daily_spend_facts f
        JOIN vendors v ON v.id = f.vendor_id WHERE f.org_id = :o AND f.fact_date BETWEEN :s AND :e
        GROUP BY 1, 2 ORDER BY cost DESC, v.code"""), q)]
    by_team = [m.TeamSpend(team_id=r.id, name=r.name, is_system=r.is_system, cost_usd=r.cost, share=_share(r.cost, grand))
               for r in ctx.conn.execute(text("""
        SELECT t.id, t.name, t.is_system, sum(f.cost_usd) AS cost FROM daily_spend_facts f
        JOIN teams t ON t.id = f.team_id WHERE f.org_id = :o AND f.fact_date BETWEEN :s AND :e
        GROUP BY 1, 2, 3 ORDER BY cost DESC, t.name"""), q)]
    daily = [m.DayPoint(date=r.fact_date, cost_usd=r.cost) for r in ctx.conn.execute(text("""
        SELECT fact_date, sum(cost_usd) AS cost FROM daily_spend_facts
        WHERE org_id = :o AND fact_date BETWEEN :s AND :e GROUP BY 1 ORDER BY 1"""), q)]
    tops = [m.EngineerSpend(engineer_id=r.id, name=r.display_name, team=r.team, is_unallocated=r.is_unallocated,
                            cost_usd=r.cost) for r in ctx.conn.execute(text("""
        SELECT e.id, e.display_name, t.name AS team, e.is_unallocated, sum(f.cost_usd) AS cost
        FROM daily_spend_facts f JOIN engineers e ON e.id = f.engineer_id JOIN teams t ON t.id = e.team_id
        WHERE f.org_id = :o AND f.fact_date BETWEEN :s AND :e GROUP BY 1, 2, 3, 4
        ORDER BY cost DESC, e.display_name LIMIT :n"""), {**q, "n": top})]
    unalloc = ctx.conn.execute(text("""SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts
        WHERE org_id = :o AND fact_date BETWEEN :s AND :e AND attribution_status = 'UNALLOCATED'"""), q).scalar_one()
    budgets = [m.BudgetStatus(scope_type=b.scope_type, name=b.name, month=b.month, budget_usd=b.budget, mtd_usd=b.mtd,
                              projected_usd=b.projected, status=b.status)
               for b in budget_risk.projections(ctx.conn, ctx.org_id, ctx.as_of)]
    reconciles = (sum((v.cost_usd for v in by_vendor), Decimal(0)) == grand
                  == sum((t.cost_usd for t in by_team), Decimal(0)) == sum((d.cost_usd for d in daily), Decimal(0)))
    return ctx.ok(m.Overview(
        window=_window(start, end), total_usd=grand, previous_total_usd=prev,
        change_pct=((grand - prev) / prev * 100).quantize(Decimal("0.01")) if prev else None,
        unallocated_usd=unalloc, unallocated_share=_share(unalloc, grand), by_vendor=by_vendor, by_team=by_team,
        daily=daily, top_engineers=tops, budgets=budgets, breakdowns_reconcile=reconciles))


# ------------------------------------------------------------------ /forecast
@router.get("/forecast", response_model=Envelope[m.ForecastOut])
def forecast(scope_type: str = Query("ORG", pattern="^(ORG|VENDOR|TEAM)$"), scope_id: UUID | None = None,
             granularity: str = Query("MONTH", pattern="^(MONTH|DAY)$"), ctx: Ctx = Depends(get_ctx)):
    if scope_type == "ORG":
        scope_id = ctx.org_id
    elif scope_id is None:
        raise HTTPException(422, "scope_id is required for VENDOR and TEAM scopes")
    run = ctx.conn.execute(text("""
        SELECT run_id, generated_at, as_of_date, method_version FROM forecasts
        WHERE org_id = :o AND scope_type = :t AND scope_id = :s ORDER BY generated_at DESC LIMIT 1"""),
                           {"o": ctx.org_id, "t": scope_type, "s": scope_id}).one_or_none()
    if run is None:
        raise HTTPException(404, "no forecast exists for this scope; run `python -m app.forecasting forecast`")
    series: dict[str, list[m.ForecastPoint]] = {}
    for r in ctx.conn.execute(text("""
        SELECT component, target_date, p10_usd, p50_usd, p90_usd FROM forecasts
        WHERE run_id = :r AND scope_type = :t AND scope_id = :s AND granularity = :g ORDER BY target_date"""),
                              {"r": run.run_id, "t": scope_type, "s": scope_id, "g": granularity}):
        series.setdefault(r.component, []).append(
            m.ForecastPoint(period=r.target_date, p10_usd=r.p10_usd, p50_usd=r.p50_usd, p90_usd=r.p90_usd))
    scope_col = {"ORG": None, "VENDOR": "vendor_id", "TEAM": "team_id"}[scope_type]
    where = f"AND {scope_col} = :s" if scope_col else ""
    last = run.as_of_date
    history = [m.HistoryPoint(month=r.mo, cost_usd=r.cost, complete=r.last_day >= _eom(r.mo) or False)
               for r in ctx.conn.execute(text(f"""
        SELECT date_trunc('month', fact_date)::date AS mo, sum(cost_usd) AS cost, max(fact_date) AS last_day
        FROM daily_spend_facts WHERE org_id = :o AND fact_date <= :a {where} GROUP BY 1 ORDER BY 1"""),
                                    {"o": ctx.org_id, "a": last, "s": scope_id})]
    first_day = ctx.conn.execute(text(f"SELECT min(fact_date) FROM daily_spend_facts WHERE org_id = :o {where}"),
                                 {"o": ctx.org_id, "s": scope_id}).scalar_one()
    if history and first_day and first_day > history[0].month:
        history[0].complete = False  # the data window starts mid-month
    backtests = [m.BacktestSummary(horizon_days=r.horizon_days, n_folds=r.n_folds, wape=r.wape, bias=r.bias,
                                   nominal_coverage=r.nominal_coverage, empirical_coverage=r.empirical_coverage,
                                   naive_wape=Decimal(str(r.params["naive_wape"])).quantize(SIX) if "naive_wape" in r.params else None,
                                   run_at=r.run_at)
                 for r in ctx.conn.execute(text("""
        SELECT DISTINCT ON (horizon_days) horizon_days, n_folds, wape, bias, nominal_coverage, empirical_coverage,
               params, run_at FROM forecast_backtest_runs WHERE org_id = :o AND scope_type = :t AND scope_id = :s
        ORDER BY horizon_days, run_at DESC"""), {"o": ctx.org_id, "t": scope_type, "s": scope_id})]
    name = {"ORG": lambda: "Organization",
            "VENDOR": lambda: ctx.conn.execute(text("SELECT display_name FROM vendors WHERE id = :s"), {"s": scope_id}).scalar(),
            "TEAM": lambda: ctx.conn.execute(text("SELECT name FROM teams WHERE id = :s"), {"s": scope_id}).scalar()}[scope_type]()
    return ctx.ok(m.ForecastOut(
        scope_type=scope_type, scope_id=scope_id, scope_name=name or str(scope_id), run_id=run.run_id,
        generated_at=run.generated_at, as_of_date=run.as_of_date, method_version=run.method_version,
        granularity=granularity, series=[m.ForecastSeries(component=c, points=p) for c, p in sorted(series.items())],
        history=history, backtests=backtests))


def _eom(month_start: date) -> date:
    nxt = date(month_start.year + month_start.month // 12, month_start.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


# ------------------------------------------------------------------ /alerts
_ALERT_SQL = """
    SELECT a.*, v.code AS vendor, t.name AS team, e.display_name AS engineer_name
    FROM alerts a LEFT JOIN vendors v ON v.id = a.vendor_id LEFT JOIN teams t ON t.id = a.team_id
    LEFT JOIN engineers e ON e.id = a.engineer_id WHERE a.org_id = :o"""


def _alert_out(r) -> m.AlertOut:
    return m.AlertOut(id=r.id, detector=r.detector, severity=r.severity, status=r.status, title=r.title,
                      period_start=r.period_start, period_end=r.period_end, estimated_impact_usd=r.estimated_impact_usd,
                      vendor=r.vendor, team=r.team, engineer_id=r.engineer_id, engineer_name=r.engineer_name,
                      first_detected_at=r.first_detected_at, last_detected_at=r.last_detected_at,
                      resolved_at=r.resolved_at, detail=r.detail)


@router.get("/alerts", response_model=Envelope[m.AlertsOut])
def alerts(status: str = Query("ACTIVE", pattern="^(ACTIVE|OPEN|ACKNOWLEDGED|RESOLVED|ALL)$"),
           detector: str | None = Query(None, pattern="^(SPEND_SPIKE|BUDGET_RISK|POOL_EXHAUSTION|IDLE_SEATS)$"),
           limit: int = Query(50, ge=1, le=200), ctx: Ctx = Depends(get_ctx)):
    flt = {"ACTIVE": "AND a.status IN ('OPEN', 'ACKNOWLEDGED')", "ALL": ""}.get(status, "AND a.status = :st")
    if detector:
        flt += " AND a.detector = :d"
    rows = ctx.conn.execute(text(f"""{_ALERT_SQL} {flt}
        ORDER BY CASE a.severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 ELSE 2 END,
                 a.estimated_impact_usd DESC NULLS LAST, a.last_detected_at DESC, a.id LIMIT :n"""),
                            {"o": ctx.org_id, "st": status, "d": detector, "n": limit}).all()
    out = [_alert_out(r) for r in rows]
    return ctx.ok(m.AlertsOut(
        alerts=out, by_status=_count(out, "status"), by_severity=_count(out, "severity"),
        open_impact_usd=sum((a.estimated_impact_usd or Decimal(0) for a in out if a.status != "RESOLVED"), Decimal(0))))


def _count(items, attr: str) -> dict[str, int]:
    res: dict[str, int] = {}
    for i in items:
        res[getattr(i, attr)] = res.get(getattr(i, attr), 0) + 1
    return res


@router.post("/alerts/{alert_id}/acknowledge", response_model=Envelope[m.AlertOut])
def acknowledge(alert_id: UUID, ctx: Ctx = Depends(get_ctx)):
    n = ctx.conn.execute(text("""UPDATE alerts SET status = 'ACKNOWLEDGED'
        WHERE id = :i AND org_id = :o AND status = 'OPEN'"""), {"i": alert_id, "o": ctx.org_id}).rowcount
    ctx.conn.commit()
    row = ctx.conn.execute(text(f"{_ALERT_SQL} AND a.id = :i"), {"o": ctx.org_id, "i": alert_id}).one_or_none()
    if row is None:
        raise HTTPException(404, "alert not found")
    if not n and row.status != "ACKNOWLEDGED":
        raise HTTPException(409, f"alert is {row.status}; only OPEN alerts can be acknowledged")
    return ctx.ok(_alert_out(row))


# ------------------------------------------------------------------ /engineers/{id}
@router.get("/engineers/{engineer_id}", response_model=Envelope[m.EngineerOut])
def engineer(engineer_id: UUID, ctx: Ctx = Depends(get_ctx)):
    profile = build_profile(ctx.conn, ctx.org_id, engineer_id, ctx.as_of)
    if profile is None:
        raise HTTPException(404, "engineer not found")
    q = {"o": ctx.org_id, "e": engineer_id, "s": profile.window_start, "a": profile.window_end}
    is_unalloc = ctx.conn.execute(text("SELECT is_unallocated FROM engineers WHERE id = :e"), q).scalar_one()
    by_model = [m.SpendLine(vendor=r.vendor, model=r.model, cost_usd=r.cost) for r in ctx.conn.execute(text("""
        SELECT v.code AS vendor, mo.code AS model, sum(f.cost_usd) AS cost FROM daily_spend_facts f
        JOIN vendors v ON v.id = f.vendor_id JOIN models mo ON mo.id = f.model_id
        WHERE f.org_id = :o AND f.engineer_id = :e AND f.fact_date BETWEEN :s AND :a
        GROUP BY 1, 2 ORDER BY cost DESC, 1, 2"""), q)]
    daily = [m.DayPoint(date=r.fact_date, cost_usd=r.cost) for r in ctx.conn.execute(text("""
        SELECT fact_date, sum(cost_usd) AS cost FROM daily_spend_facts
        WHERE org_id = :o AND engineer_id = :e AND fact_date BETWEEN :s AND :a GROUP BY 1 ORDER BY 1"""), q)]
    items = evaluate(profile)
    mine = ctx.conn.execute(text(f"{_ALERT_SQL} AND a.engineer_id = :e ORDER BY a.period_start DESC"), q).all()
    return ctx.ok(m.EngineerOut(
        engineer_id=engineer_id, name=profile.name, email=profile.email, team=profile.team, is_unallocated=is_unalloc,
        window=_window(profile.window_start, profile.window_end), total_usd=profile.total_30d, by_model=by_model,
        daily=daily, potential_savings_usd_per_30d=total_savings(items), alerts=[_alert_out(r) for r in mine],
        guidance=[m.GuidanceOut(rule_id=g.rule_id, priority=g.priority, title=g.title, message=g.message,
                                est_savings_usd_per_30d=g.est_savings_usd, evidence=_plain(g.evidence)) for g in items]))


def _plain(o):
    from app.detectors.common import jsonable
    return jsonable(o)


# ------------------------------------------------------------------ /health/vendors
@router.get("/health/vendors", response_model=Envelope[m.VendorsHealthOut])
def vendor_health(runs: int = Query(5, ge=1, le=25), ctx: Ctx = Depends(get_ctx)):
    fresh = get_data_freshness(ctx.conn, ctx.now)
    meta = {r.code: r for r in ctx.conn.execute(text("SELECT id, code, display_name, billing_timezone FROM vendors"))}
    out = []
    for v in fresh.vendors:
        info = meta[v.vendor]
        recent = [m.SyncRunOut(id=r.id, status=r.status, window_start=r.window_start, window_end=r.window_end,
                               started_at=r.started_at, finished_at=r.finished_at, pages_fetched=r.pages_fetched,
                               pages_failed=r.pages_failed, rate_limit_hits=r.rate_limit_hits, retries=r.retries,
                               records_upserted=r.records_upserted, error_message=r.error_message)
                  for r in ctx.conn.execute(text("""
            SELECT * FROM sync_runs WHERE vendor_id = :v ORDER BY started_at DESC, id LIMIT :n"""), {"v": info.id, "n": runs})]
        out.append(m.VendorHealthOut(vendor=v.vendor, name=info.display_name, status=v.status,
                                     billing_timezone=info.billing_timezone, expected_lag_hours=v.expected_lag_hours,
                                     lag_hours=v.lag_hours, data_through=v.data_through,
                                     last_success_at=v.last_success_at, recent_runs=recent))
    return ctx.ok(m.VendorsHealthOut(vendors=out))


# ------------------------------------------------------------------ /reconciliation
@router.get("/reconciliation", response_model=Envelope[m.ReconciliationOut])
def reconciliation(start: date | None = None, end: date | None = None, ctx: Ctx = Depends(get_ctx)):
    lo, hi = ctx.conn.execute(text("SELECT min(fact_date), max(fact_date) FROM daily_spend_facts WHERE org_id = :o"),
                              {"o": ctx.org_id}).one()
    if lo is None:
        raise HTTPException(404, "no spend data has been ingested yet")
    start, end = start or lo, end or hi
    if start > end:
        raise HTTPException(422, "start must be on or before end")
    r = reconcile(ctx.conn, ctx.org_id, start, end)
    return ctx.ok(m.ReconciliationOut(
        window=_window(start, end), org_total_usd=r.org_total, unallocated_usd=r.unallocated_total,
        views=[m.ReconView(name=k, total_usd=v, diff_usd=abs(v - r.org_total)) for k, v in r.view_totals.items()],
        max_abs_diff_usd=r.max_abs_diff, tolerance_usd=TOLERANCE, ok=r.ok))
