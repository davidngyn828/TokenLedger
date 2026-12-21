"""Reconciliation: every customer-facing breakdown must sum to the same total, to $0.000001.

Each view below is a separate query over the single daily_spend_facts table, summed in Python
Decimal. `reconcile` compares them against the org total (and against a ground-truth total if given).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import Connection, text

TOLERANCE = Decimal("0.000001")

_VIEWS = {
    "team": "SELECT team_id::text AS k, cost_usd FROM daily_spend_facts",
    "vendor": "SELECT vendor_id::text AS k, cost_usd FROM daily_spend_facts",
    "engineer": "SELECT engineer_id::text AS k, cost_usd FROM daily_spend_facts",
    "day": "SELECT fact_date::text AS k, cost_usd FROM daily_spend_facts",
    "model": "SELECT model_id::text AS k, cost_usd FROM daily_spend_facts",
    "category": "SELECT cost_category AS k, cost_usd FROM daily_spend_facts",
}


@dataclass(frozen=True)
class Reconciliation:
    start: date
    end: date
    org_total: Decimal
    view_totals: dict[str, Decimal]
    unallocated_total: Decimal
    max_abs_diff: Decimal
    ok: bool


def _sum(conn: Connection, sql: str, org_id, start: date, end: date) -> Decimal:
    q = text(f"{sql} WHERE org_id = :o AND fact_date BETWEEN :s AND :e")
    return sum((r.cost_usd for r in conn.execute(q, {"o": org_id, "s": start, "e": end})), Decimal(0))


def reconcile(conn: Connection, org_id, start: date, end: date,
              expected_total: Decimal | None = None) -> Reconciliation:
    org_total = conn.execute(text("""
        SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts
        WHERE org_id = :o AND fact_date BETWEEN :s AND :e"""), {"o": org_id, "s": start, "e": end}).scalar_one()
    totals = {name: _sum(conn, sql, org_id, start, end) for name, sql in _VIEWS.items()}
    unalloc = conn.execute(text("""
        SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts
        WHERE org_id = :o AND fact_date BETWEEN :s AND :e AND attribution_status = 'UNALLOCATED'"""),
        {"o": org_id, "s": start, "e": end}).scalar_one()
    diffs = [abs(t - org_total) for t in totals.values()]
    if expected_total is not None:
        diffs.append(abs(expected_total - org_total))
    worst = max(diffs, default=Decimal(0))
    return Reconciliation(start, end, org_total, totals, unalloc, worst, worst <= TOLERANCE)
