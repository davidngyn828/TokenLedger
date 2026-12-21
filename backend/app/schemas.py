"""Response envelope shared by every endpoint (invariant 4: data_freshness is always present)."""

from datetime import datetime
from decimal import Decimal
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel

HealthStatus = Literal["HEALTHY", "DEGRADED", "STALE", "FAILED"]


class VendorFreshness(BaseModel):
    vendor: str
    status: HealthStatus
    last_success_at: datetime | None
    data_through: datetime | None  # vendor watermark: data is complete up to here
    lag_hours: Decimal | None  # now - data_through
    expected_lag_hours: int


class DataFreshness(BaseModel):
    as_of: datetime
    overall_status: HealthStatus
    vendors: list[VendorFreshness]


T = TypeVar("T")


class Envelope(BaseModel, Generic[T]):
    data: T
    data_freshness: DataFreshness
