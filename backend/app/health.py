"""Honest vendor health, computed purely from sync_runs and vendor thresholds.

Precedence (worst wins):
  FAILED    the last `failed_after_consecutive_failures` finished runs all FAILED
  STALE     never synced, or data_through is older than expected_lag + stale_after hours
  DEGRADED  the latest finished run was PARTIAL, or FAILED (but under the FAILED threshold)
  HEALTHY   otherwise

Lag is always measured from the vendor's completeness watermark (data_through), never from when
we last ran: a sync that succeeds but only sees data through two days ago reports a two-day lag.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from app.schemas import DataFreshness, HealthStatus, VendorFreshness

_SEVERITY: dict[HealthStatus, int] = {"HEALTHY": 0, "DEGRADED": 1, "STALE": 2, "FAILED": 3}

_VENDORS = text("""
    SELECT id, code, expected_lag_hours, stale_after_hours, failed_after_consecutive_failures
    FROM vendors ORDER BY code""")
_RUNS = text("""
    SELECT status, finished_at, vendor_watermark FROM sync_runs
    WHERE vendor_id = :v AND status <> 'RUNNING'
    ORDER BY finished_at DESC, started_at DESC LIMIT 50""")


def classify(statuses_newest_first: list[str], lag_hours: Decimal | None, expected_lag: int,
             stale_after: int, failed_after: int) -> HealthStatus:
    recent = statuses_newest_first[:failed_after]
    if len(recent) == failed_after and all(s == "FAILED" for s in recent):
        return "FAILED"
    if lag_hours is None or lag_hours > expected_lag + stale_after:
        return "STALE"
    if statuses_newest_first and statuses_newest_first[0] in ("PARTIAL", "FAILED"):
        return "DEGRADED"
    return "HEALTHY"


def get_data_freshness(conn: Connection, now: datetime | None = None) -> DataFreshness:
    now = now or datetime.now(UTC)
    vendors: list[VendorFreshness] = []
    for v in conn.execute(_VENDORS).mappings():
        runs = conn.execute(_RUNS, {"v": v["id"]}).mappings().all()
        marks = [r["vendor_watermark"] for r in runs
                 if r["status"] in ("SUCCEEDED", "PARTIAL") and r["vendor_watermark"]]
        data_through = max(marks) if marks else None
        successes = [r["finished_at"] for r in runs if r["status"] == "SUCCEEDED"]
        lag = (Decimal(str((now - data_through).total_seconds())) / Decimal(3600)
               if data_through else None)
        status = classify([r["status"] for r in runs], lag, v["expected_lag_hours"],
                          v["stale_after_hours"], v["failed_after_consecutive_failures"])
        vendors.append(VendorFreshness(
            vendor=v["code"], status=status,
            last_success_at=max(successes) if successes else None,
            data_through=data_through,
            lag_hours=lag.quantize(Decimal("0.01")) if lag is not None else None,
            expected_lag_hours=v["expected_lag_hours"]))
    overall: HealthStatus = max((v.status for v in vendors), key=_SEVERITY.__getitem__, default="STALE")
    return DataFreshness(as_of=now, overall_status=overall, vendors=vendors)
