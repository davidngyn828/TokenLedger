"""SPEND_SPIKE: an engineer's daily variable spend far above their own recent normal.

Per engineer, for each active day, the baseline is the median of their previous (up to) 28 ACTIVE days
(weekends and days off do not drag it down); robust sigma = 1.4826 * MAD. A day is flagged when
    cost > baseline + max(5 sigma, 2 x baseline, $25)
Flagged days (gap <= 1 day) merge into one episode = one alert. Impact = sum(cost - baseline) over the
episode. OPEN while the episode ended within the last 14 days, otherwise RESOLVED (aged out).
"""

from datetime import date, timedelta
from decimal import Decimal

import numpy as np
from sqlalchemy import Connection, text

from app.detectors.common import Alert, q6

MIN_HISTORY = 10
LOOKBACK_ACTIVE = 28
MIN_EXCESS = 25.0
OPEN_WINDOW_DAYS = 14


def detect(conn: Connection, org_id, as_of: date) -> list[Alert]:
    rows = conn.execute(text("""
        SELECT fact_date, engineer_id, sum(cost_usd) AS cost FROM daily_spend_facts
        WHERE org_id = :o AND cost_category <> 'SEAT_FEE' AND fact_date <= :a GROUP BY 1, 2"""),
        {"o": org_id, "a": as_of}).all()
    if not rows:
        return []
    first = min(r.fact_date for r in rows)
    n = (as_of - first).days + 1
    by_eng: dict[object, dict[int, Decimal]] = {}
    for r in rows:
        by_eng.setdefault(r.engineer_id, {})[(r.fact_date - first).days] = r.cost
    people = {r.id: r for r in conn.execute(text(
        "SELECT id, team_id, display_name, email FROM engineers WHERE org_id = :o"), {"o": org_id})}

    alerts: list[Alert] = []
    for eng_id, cost_by_day in by_eng.items():
        series = np.zeros(n)
        for i, c in cost_by_day.items():
            series[i] = float(c)  # statistics only; amounts below are recomputed in Decimal
        flagged: list[tuple[int, float]] = []
        for i in np.flatnonzero(series > 0):
            hist = series[:i][series[:i] > 0][-LOOKBACK_ACTIVE:]
            if len(hist) < MIN_HISTORY:
                continue
            med = float(np.median(hist))
            sigma = 1.4826 * float(np.median(np.abs(hist - med)))
            if series[i] > med + max(5 * sigma, 2 * med, MIN_EXCESS):
                flagged.append((int(i), med))
        for ep in _episodes(flagged):
            alerts.append(_alert(conn, org_id, people[eng_id], first, ep, cost_by_day, as_of))
    return alerts


def _episodes(flagged: list[tuple[int, float]]) -> list[list[tuple[int, float]]]:
    eps: list[list[tuple[int, float]]] = []
    for item in flagged:
        if eps and item[0] - eps[-1][-1][0] <= 2:
            eps[-1].append(item)
        else:
            eps.append([item])
    return eps


def _alert(conn, org_id, person, first: date, ep, cost_by_day, as_of: date) -> Alert:
    start, end = first + timedelta(days=ep[0][0]), first + timedelta(days=ep[-1][0])
    impact = sum((max(cost_by_day[i] - Decimal(repr(med)), Decimal(0)) for i, med in ep), Decimal(0))
    peak = max(cost_by_day[i] for i, _ in ep)
    baseline = Decimal(repr(float(np.median([m for _, m in ep]))))
    models = conn.execute(text("""
        SELECT v.id AS vendor_id, v.code AS vendor, m.code AS model, sum(f.cost_usd) AS cost
        FROM daily_spend_facts f JOIN vendors v ON v.id = f.vendor_id JOIN models m ON m.id = f.model_id
        WHERE f.org_id = :o AND f.engineer_id = :e AND f.cost_category <> 'SEAT_FEE'
          AND f.fact_date BETWEEN :s AND :t GROUP BY 1, 2, 3 ORDER BY cost DESC"""),
        {"o": org_id, "e": person.id, "s": start, "t": end}).all()
    sev = "CRITICAL" if impact >= 1000 else "WARNING" if impact >= 200 else "INFO"
    top = models[0] if models else None
    return Alert(
        detector="SPEND_SPIKE", severity=sev,
        status="OPEN" if (as_of - end).days <= OPEN_WINDOW_DAYS else "RESOLVED",
        dedupe_key=f"spike:{person.id}:{start}",
        title=f"{person.display_name}: {top.vendor if top else 'usage'} spend spiked to "
              f"${q6(peak):,.2f}/day (normal ${baseline:,.2f})",
        period_start=start, period_end=end, impact=q6(impact),
        vendor_id=top.vendor_id if top else None, team_id=person.team_id, engineer_id=person.id,
        detail={"engineer_email": person.email, "days_flagged": len(ep), "peak_daily_usd": q6(peak),
                "baseline_daily_usd": q6(baseline),
                "multiple_of_baseline": (peak / baseline).quantize(Decimal("0.1")) if baseline else None,
                "top_models": [{"vendor": m.vendor, "model": m.model, "cost_usd": m.cost} for m in models[:3]]},
    )
