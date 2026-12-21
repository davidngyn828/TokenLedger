"""Shared detector types. Detectors are pure reads over daily_spend_facts: they return Alert
candidates; app.detectors.store persists them idempotently. Money stays Decimal; floats are used only
for statistical thresholds (never for an amount that is shown or stored)."""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

SIX = Decimal("0.000001")
SEVERITY_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}


def q6(x: Decimal) -> Decimal:
    return x.quantize(SIX, rounding=ROUND_HALF_UP)


def month_start(d: date) -> date:
    return date(d.year, d.month, 1)


@dataclass
class Alert:
    detector: str  # SPEND_SPIKE | BUDGET_RISK | POOL_EXHAUSTION | IDLE_SEATS
    severity: str  # INFO | WARNING | CRITICAL
    status: str  # OPEN | RESOLVED (what the detector believes now; ACKNOWLEDGED is a human state)
    dedupe_key: str
    title: str
    period_start: date
    period_end: date
    detail: dict[str, Any] = field(default_factory=dict)
    impact: Decimal | None = None  # estimated dollars at stake (overrun, overage, waste)
    vendor_id: object | None = None
    team_id: object | None = None
    engineer_id: object | None = None


def jsonable(o: Any) -> Any:
    """Decimal -> str (never float), date -> iso, recursively."""
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, UUID):
        return str(o)
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, dict):
        return {k: jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [jsonable(v) for v in o]
    return o
