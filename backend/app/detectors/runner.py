from datetime import UTC, date, datetime

from sqlalchemy import Engine, text

from app.detectors import budget_risk, idle_seats, pool_exhaustion, spend_spike
from app.detectors.common import Alert
from app.detectors.store import save_alerts
from app.forecasting.data import common_as_of

DETECTORS = {
    "SPEND_SPIKE": spend_spike.detect,
    "BUDGET_RISK": budget_risk.detect,
    "POOL_EXHAUSTION": pool_exhaustion.detect,
    "IDLE_SEATS": idle_seats.detect,
}


def run_detectors(engine: Engine, org_slug: str, *, as_of: date | None = None, now: datetime | None = None,
                  only: list[str] | None = None, persist: bool = True) -> tuple[date, list[Alert]]:
    now = now or datetime.now(UTC)
    names = only or list(DETECTORS)
    with engine.connect() as c:
        org_id = c.execute(text("SELECT id FROM organizations WHERE slug = :s"), {"s": org_slug}).scalar_one()
        as_of = as_of or common_as_of(c, org_id)
        alerts = [a for n in names for a in DETECTORS[n](c, org_id, as_of)]
    if persist:
        save_alerts(engine, org_id, alerts, names, now)
    return as_of, alerts
