"""IDLE_SEATS: paid seats with no vendor activity for >= 30 days.

Per (vendor, engineer) holding a seat now: idle_days = days since the last day with any activity on
ANY of that vendor's facts for the engineer (a Cursor seat's activity lives on its request rows), or
since the seat started if it was never used. One alert per vendor lists the idle seats, including seats
parked on UNALLOCATED (e.g. a departed employee's licence that is still being billed).
Impact = the monthly price of the idle seats (what releasing them saves per month).
"""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Connection, text

from app.detectors.common import Alert, q6

IDLE_DAYS = 30
WINDOW = 30


def detect(conn: Connection, org_id, as_of: date) -> list[Alert]:
    seats = conn.execute(text("""
        WITH seat AS (
            SELECT vendor_id, engineer_id, min(fact_date) AS seat_since, max(fact_date) AS seat_last,
                   sum(cost_usd) FILTER (WHERE fact_date > :w) AS cost_30d
            FROM daily_spend_facts WHERE org_id = :o AND cost_category = 'SEAT_FEE' AND fact_date <= :a
            GROUP BY vendor_id, engineer_id),
        act AS (
            SELECT vendor_id, engineer_id, max(fact_date) AS last_active FROM daily_spend_facts
            WHERE org_id = :o AND activity_count > 0 AND fact_date <= :a GROUP BY vendor_id, engineer_id)
        SELECT s.vendor_id, v.code, v.display_name, s.engineer_id, e.email, e.display_name AS person,
               e.team_id, e.is_unallocated, s.seat_since, a.last_active, s.cost_30d
        FROM seat s JOIN vendors v ON v.id = s.vendor_id JOIN engineers e ON e.id = s.engineer_id
        LEFT JOIN act a ON a.vendor_id = s.vendor_id AND a.engineer_id = s.engineer_id
        WHERE s.seat_last >= :recent"""),
        {"o": org_id, "a": as_of, "w": as_of - timedelta(days=WINDOW), "recent": as_of - timedelta(days=3)}).all()
    prices = {r.vendor_id: r.price for r in conn.execute(text("""
        SELECT m.vendor_id, p.unit_price_usd AS price FROM model_pricing_versions p
        JOIN models m ON m.id = p.model_id
        WHERE m.model_kind = 'SEAT' AND p.valid_during @> CAST(:a AS date)"""), {"a": as_of})}
    by_vendor: dict[object, list] = {}
    for s in seats:
        since = s.last_active or s.seat_since
        idle = (as_of - since).days + (0 if s.last_active else 1)
        if idle >= IDLE_DAYS:
            by_vendor.setdefault(s.vendor_id, []).append((idle, s))
    alerts = []
    for vendor_id, items in by_vendor.items():
        items.sort(key=lambda t: (-t[0], t[1].email))
        monthly = prices[vendor_id]
        impact = monthly * len(items)
        sev = "WARNING" if len(items) >= 5 or impact >= 200 else "INFO"
        vname = items[0][1].display_name
        alerts.append(Alert(
            "IDLE_SEATS", sev, "OPEN", f"idle:{vendor_id}",
            f"{len(items)} idle {vname} seats (no activity for {IDLE_DAYS}+ days)",
            as_of - timedelta(days=WINDOW - 1), as_of, impact=q6(impact), vendor_id=vendor_id,
            detail={"vendor": items[0][1].code, "idle_threshold_days": IDLE_DAYS, "seat_count": len(items),
                    "monthly_seat_price_usd": monthly, "monthly_waste_usd": q6(impact),
                    "annualized_waste_usd": q6(impact * 12),
                    "seats": [{"engineer_id": s.engineer_id, "email": s.email, "name": s.person,
                               "unallocated": s.is_unallocated, "idle_days": idle,
                               "never_used": s.last_active is None, "seat_cost_30d_usd": q6(s.cost_30d or Decimal(0))}
                              for idle, s in items]}))
    return alerts
