"""Idempotent alert persistence.

Alerts are keyed by (org_id, dedupe_key). Re-running a detector UPDATES the alert (last_detected_at,
severity, detail, impact) and never duplicates it. State machine:
  detected, previously OPEN/none         -> OPEN
  detected, previously ACKNOWLEDGED      -> stays ACKNOWLEDGED (a human decision is not overwritten)
  detected, previously RESOLVED          -> reopened to OPEN (unless the detector itself says RESOLVED)
  detector says RESOLVED (aged out/over) -> RESOLVED
  NOT detected this run                  -> OPEN/ACKNOWLEDGED alerts of the detectors that ran -> RESOLVED
"""

import json
from datetime import datetime

from sqlalchemy import Engine, text

from app.detectors.common import Alert, jsonable

_UPSERT = text("""
    INSERT INTO alerts (org_id, detector, severity, status, vendor_id, team_id, engineer_id, period_start,
                        period_end, title, detail, estimated_impact_usd, dedupe_key, first_detected_at,
                        last_detected_at, resolved_at)
    VALUES (:org, :detector, :severity, :status, :vendor_id, :team_id, :engineer_id, :ps, :pe, :title,
            CAST(:detail AS jsonb), :impact, :key, :now, :now, CASE WHEN :status = 'RESOLVED' THEN :now END)
    ON CONFLICT (org_id, dedupe_key) DO UPDATE SET
        severity = EXCLUDED.severity, vendor_id = EXCLUDED.vendor_id, team_id = EXCLUDED.team_id,
        engineer_id = EXCLUDED.engineer_id, period_start = EXCLUDED.period_start,
        period_end = EXCLUDED.period_end, title = EXCLUDED.title, detail = EXCLUDED.detail,
        estimated_impact_usd = EXCLUDED.estimated_impact_usd, last_detected_at = :now,
        status = CASE WHEN EXCLUDED.status = 'RESOLVED' THEN 'RESOLVED'
                      WHEN alerts.status = 'ACKNOWLEDGED' THEN 'ACKNOWLEDGED' ELSE 'OPEN' END,
        resolved_at = CASE WHEN EXCLUDED.status = 'RESOLVED' THEN COALESCE(alerts.resolved_at, :now)
                           WHEN alerts.status = 'ACKNOWLEDGED' THEN NULL ELSE NULL END
""")

_RESOLVE_MISSING = text("""
    UPDATE alerts SET status = 'RESOLVED', resolved_at = :now
    WHERE org_id = :org AND detector = ANY(:detectors) AND status <> 'RESOLVED'
      AND dedupe_key <> ALL(:keys)""")


def save_alerts(engine: Engine, org_id, alerts: list[Alert], detectors_run: list[str], now: datetime) -> int:
    """Upsert candidates, then resolve alerts of the detectors that ran which were not re-detected."""
    with engine.begin() as c:
        if alerts:
            c.execute(_UPSERT, [{
                "org": org_id, "detector": a.detector, "severity": a.severity, "status": a.status,
                "vendor_id": a.vendor_id, "team_id": a.team_id, "engineer_id": a.engineer_id,
                "ps": a.period_start, "pe": a.period_end, "title": a.title,
                "detail": json.dumps(jsonable(a.detail)), "impact": a.impact, "key": a.dedupe_key, "now": now,
            } for a in alerts])
        c.execute(_RESOLVE_MISSING, {"org": org_id, "detectors": detectors_run, "now": now,
                                     "keys": [a.dedupe_key for a in alerts]})
    return len(alerts)
