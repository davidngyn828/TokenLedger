"""Vendor data freshness.

PROVISIONAL (Milestone 1): only distinguishes "never synced / too old" (STALE) from HEALTHY.
Milestone 2 replaces this with the full HEALTHY/DEGRADED/STALE/FAILED computation driven by
sync_runs outcomes, partial pages and consecutive failures.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from app.schemas import DataFreshness, HealthStatus, VendorFreshness

_SQL = text(
    """
    SELECT v.code,
           v.expected_lag_hours,
           v.stale_after_hours,
           max(s.finished_at)       FILTER (WHERE s.status = 'SUCCEEDED')              AS last_success_at,
           max(s.vendor_watermark)  FILTER (WHERE s.status IN ('SUCCEEDED', 'PARTIAL')) AS data_through
    FROM vendors v
    LEFT JOIN sync_runs s ON s.vendor_id = v.id
    GROUP BY v.id
    ORDER BY v.code
    """
)

_SEVERITY: dict[HealthStatus, int] = {"HEALTHY": 0, "DEGRADED": 1, "STALE": 2, "FAILED": 3}


def get_data_freshness(conn: Connection, now: datetime | None = None) -> DataFreshness:
    now = now or datetime.now(UTC)
    vendors: list[VendorFreshness] = []
    for row in conn.execute(_SQL).mappings():
        data_through = row["data_through"]
        lag = (
            Decimal(str((now - data_through).total_seconds())) / Decimal(3600)
            if data_through
            else None
        )
        stale = lag is None or lag > row["expected_lag_hours"] + row["stale_after_hours"]
        vendors.append(
            VendorFreshness(
                vendor=row["code"],
                status="STALE" if stale else "HEALTHY",
                last_success_at=row["last_success_at"],
                data_through=data_through,
                lag_hours=lag.quantize(Decimal("0.01")) if lag is not None else None,
                expected_lag_hours=row["expected_lag_hours"],
            )
        )
    overall: HealthStatus = max((v.status for v in vendors), key=_SEVERITY.__getitem__, default="STALE")
    return DataFreshness(as_of=now, overall_status=overall, vendors=vendors)
