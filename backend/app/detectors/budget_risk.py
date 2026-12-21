"""BUDGET_RISK: month-to-date spend plus a run-rate projection against vendor-contract and team budgets.

  projected = MTD + (mean daily spend of the last 14 days) x (days left in the month)
  BREACHED         MTD already >= budget                   -> CRITICAL
  PROJECTED_OVER   projected >= budget                     -> WARNING
  NEAR_LIMIT       projected >= 90% of budget              -> INFO
The run-rate is deliberately simple and includes any recent spike days; the forecast (Milestone 3)
is the statistical view, this is the "will we blow the budget THIS month" tripwire.
"""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Connection, text

from app.detectors.common import Alert, month_start, q6

RUN_RATE_DAYS = 14
NEAR = Decimal("0.9")


@dataclass
class BudgetProjection:
    scope_type: str  # VENDOR | TEAM
    scope_id: object
    name: str
    vendor_id: object | None
    team_id: object | None
    month: date
    budget: Decimal
    mtd: Decimal
    run_rate: Decimal
    projected: Decimal
    status: str  # BREACHED | PROJECTED_OVER | NEAR_LIMIT | ON_TRACK


def _status(budget: Decimal, mtd: Decimal, projected: Decimal) -> str:
    if mtd >= budget:
        return "BREACHED"
    if projected >= budget:
        return "PROJECTED_OVER"
    return "NEAR_LIMIT" if projected >= budget * NEAR else "ON_TRACK"


def projections(conn: Connection, org_id, as_of: date) -> list[BudgetProjection]:
    m0 = month_start(as_of)
    days_left = calendar.monthrange(as_of.year, as_of.month)[1] - as_of.day
    scopes = [("VENDOR", r.vendor_id, r.name, r.vendor_id, None, r.budget) for r in conn.execute(text("""
        SELECT c.vendor_id, v.display_name AS name, c.monthly_budget_usd AS budget FROM contracts_and_pools c
        JOIN vendors v ON v.id = c.vendor_id WHERE c.org_id = :o AND c.monthly_budget_usd IS NOT NULL
        ORDER BY v.code"""), {"o": org_id})]
    scopes += [("TEAM", r.id, r.name, None, r.id, r.budget) for r in conn.execute(text("""
        SELECT id, name, monthly_budget_usd AS budget FROM teams
        WHERE org_id = :o AND monthly_budget_usd IS NOT NULL AND NOT is_system ORDER BY name"""), {"o": org_id})]
    out = []
    for st, sid, name, vendor_id, team_id, budget in scopes:
        col = "vendor_id" if vendor_id else "team_id"
        sums = conn.execute(text(f"""
            SELECT COALESCE(sum(cost_usd) FILTER (WHERE fact_date >= :m0), 0) AS mtd,
                   COALESCE(sum(cost_usd) FILTER (WHERE fact_date > :r0), 0) AS recent
            FROM daily_spend_facts WHERE org_id = :o AND {col} = :s AND fact_date <= :a"""),
            {"o": org_id, "s": sid, "m0": m0, "r0": as_of - timedelta(days=RUN_RATE_DAYS), "a": as_of}).one()
        rate = q6(sums.recent / RUN_RATE_DAYS)
        projected = q6(sums.mtd + rate * days_left)
        out.append(BudgetProjection(st, sid, name, vendor_id, team_id, m0, budget, sums.mtd, rate, projected,
                                    _status(budget, sums.mtd, projected)))
    return out


def detect(conn: Connection, org_id, as_of: date) -> list[Alert]:
    sev = {"BREACHED": "CRITICAL", "PROJECTED_OVER": "WARNING", "NEAR_LIMIT": "INFO"}
    alerts = []
    for p in projections(conn, org_id, as_of):
        if p.status == "ON_TRACK":
            continue
        pct = (p.projected / p.budget * 100).quantize(Decimal("0.1"))
        verb = {"BREACHED": "has exceeded", "PROJECTED_OVER": "is projected to exceed",
                "NEAR_LIMIT": "is projected to reach " + str(pct) + "% of"}[p.status]
        alerts.append(Alert(
            detector="BUDGET_RISK", severity=sev[p.status], status="OPEN",
            dedupe_key=f"budget:{p.scope_type.lower()}:{p.scope_id}:{p.month:%Y-%m}",
            title=f"{p.name} {verb} its {p.month:%B %Y} budget of ${p.budget:,.2f}",
            period_start=p.month, period_end=as_of, impact=q6(max(p.projected - p.budget, Decimal(0))),
            vendor_id=p.vendor_id, team_id=p.team_id,
            detail={"scope_type": p.scope_type, "status": p.status, "budget_usd": p.budget, "mtd_usd": p.mtd,
                    "run_rate_daily_usd": p.run_rate, "projected_usd": p.projected, "projected_pct_of_budget": pct,
                    "method": f"MTD + {RUN_RATE_DAYS}-day mean daily spend x remaining days"}))
    return alerts
