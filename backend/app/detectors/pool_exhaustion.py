"""POOL_EXHAUSTION: shared included-usage pools (Cursor requests) that run out, or are about to.

Cycle = UTC calendar month. pool = seats_purchased x pool_units_per_seat. Consumed = all request
activity on the pool's REQUEST model (included + overage). Per cycle:
  exhausted  cumulative requests reached the pool: alert with the exhaustion date and the overage
             actually billed. OPEN for the current cycle, RESOLVED once the cycle is over.
  at risk    current cycle, not yet exhausted, projected (consumed + 14-day mean daily x days left) >= 90%
             of the pool: WARNING if it will overrun, INFO if close. Same dedupe key as "exhausted",
             so the alert escalates in place instead of duplicating.
"""

import calendar
import math
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Connection, text

from app.detectors.common import Alert, month_start, q6

RATE_DAYS = 14


def detect(conn: Connection, org_id, as_of: date) -> list[Alert]:
    alerts: list[Alert] = []
    contracts = conn.execute(text("""
        SELECT c.id, c.vendor_id, v.display_name, c.name, c.seats_purchased * c.pool_units_per_seat AS pool
        FROM contracts_and_pools c JOIN vendors v ON v.id = c.vendor_id
        WHERE c.org_id = :o AND c.contract_type = 'SEAT_WITH_POOL'"""), {"o": org_id}).all()
    for c in contracts:
        model = conn.execute(text("""
            SELECT id FROM models WHERE vendor_id = :v AND model_kind = 'REQUEST'"""), {"v": c.vendor_id}).scalar_one()
        days = conn.execute(text("""
            SELECT fact_date, sum(activity_count) AS requests,
                   COALESCE(sum(cost_usd) FILTER (WHERE cost_category = 'POOL_OVERAGE'), 0) AS overage_usd,
                   COALESCE(sum(activity_count) FILTER (WHERE cost_category = 'POOL_OVERAGE'), 0) AS overage_req
            FROM daily_spend_facts WHERE org_id = :o AND model_id = :m AND fact_date <= :a
            GROUP BY fact_date ORDER BY fact_date"""), {"o": org_id, "m": model, "a": as_of}).all()
        price = conn.execute(text("""
            SELECT unit_price_usd FROM model_pricing_versions
            WHERE model_id = :m AND valid_during @> CAST(:a AS date)"""), {"m": model, "a": as_of}).scalar_one()
        cycles: dict[date, list] = {}
        for d in days:
            cycles.setdefault(month_start(d.fact_date), []).append(d)
        for cycle, rows in cycles.items():
            alert = _cycle_alert(c, cycle, rows, price, as_of)
            if alert:
                alerts.append(alert)
    return alerts


def _cycle_alert(c, cycle: date, rows, price: Decimal, as_of: date) -> Alert | None:
    pool = Decimal(c.pool)
    current = cycle == month_start(as_of)
    consumed, hit = Decimal(0), None
    for r in rows:
        consumed += r.requests
        if hit is None and consumed >= pool:
            hit = r.fact_date
    key, base = f"pool:{c.id}:{cycle:%Y-%m}", dict(vendor_id=c.vendor_id)
    cycle_end = date(cycle.year, cycle.month, calendar.monthrange(cycle.year, cycle.month)[1])
    if hit:
        over_usd = sum((r.overage_usd for r in rows), Decimal(0))
        over_req = sum((r.overage_req for r in rows), Decimal(0))
        return Alert(
            "POOL_EXHAUSTION", "CRITICAL" if over_usd >= 1000 else "WARNING", "OPEN" if current else "RESOLVED",
            key, f"{c.display_name} request pool exhausted on {hit:%b %d} ({cycle:%B %Y}): "
                 f"{int(over_req):,} overage requests billed",
            cycle, min(as_of, cycle_end), impact=q6(over_usd), **base,
            detail={"cycle": f"{cycle:%Y-%m}", "state": "EXHAUSTED", "pool_requests": pool,
                    "consumed_requests": consumed, "exhausted_on": hit, "overage_requests": over_req,
                    "overage_usd": over_usd, "days_before_cycle_end": (cycle_end - hit).days})
    if not current:
        return None
    recent = sum((r.requests for r in rows if r.fact_date > as_of - timedelta(days=RATE_DAYS)), Decimal(0))
    rate = recent / RATE_DAYS
    left = (cycle_end - as_of).days
    projected = consumed + rate * left
    if projected < pool * Decimal("0.9"):
        return None
    over = projected >= pool
    eta = as_of + timedelta(days=math.ceil((pool - consumed) / rate)) if over and rate > 0 else None
    return Alert(
        "POOL_EXHAUSTION", "WARNING" if over else "INFO", "OPEN", key,
        f"{c.display_name} request pool projected to " + (f"run out around {eta:%b %d}" if eta
                                                          else f"reach {projected / pool:.0%} of pool"),
        cycle, as_of, impact=q6(max(projected - pool, Decimal(0)) * price), **base,
        detail={"cycle": f"{cycle:%Y-%m}", "state": "AT_RISK", "pool_requests": pool, "consumed_requests": consumed,
                "projected_requests": projected.quantize(Decimal("1")), "projected_exhaustion": eta,
                "daily_rate_requests": rate.quantize(Decimal("0.1")), "overage_price_usd": price})
