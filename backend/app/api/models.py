"""Response models. Money is Decimal (serialised as an exact decimal string); ratios are Decimal too."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class Window(BaseModel):
    start: date
    end: date
    days: int


class VendorSpend(BaseModel):
    vendor: str
    name: str
    cost_usd: Decimal
    share: Decimal


class TeamSpend(BaseModel):
    team_id: UUID
    name: str
    is_system: bool
    cost_usd: Decimal
    share: Decimal


class DayPoint(BaseModel):
    date: date
    cost_usd: Decimal


class EngineerSpend(BaseModel):
    engineer_id: UUID
    name: str
    team: str
    is_unallocated: bool
    cost_usd: Decimal


class BudgetStatus(BaseModel):
    scope_type: str
    name: str
    month: date
    budget_usd: Decimal
    mtd_usd: Decimal
    projected_usd: Decimal
    status: str


class Overview(BaseModel):
    window: Window
    total_usd: Decimal
    previous_total_usd: Decimal
    change_pct: Decimal | None
    unallocated_usd: Decimal
    unallocated_share: Decimal
    by_vendor: list[VendorSpend]
    by_team: list[TeamSpend]
    daily: list[DayPoint]
    top_engineers: list[EngineerSpend]
    budgets: list[BudgetStatus]
    breakdowns_reconcile: bool  # vendor, team and daily sums all equal total_usd exactly


class ForecastPoint(BaseModel):
    period: date  # day, or first day of the month
    p10_usd: Decimal
    p50_usd: Decimal
    p90_usd: Decimal


class ForecastSeries(BaseModel):
    component: str
    points: list[ForecastPoint]


class HistoryPoint(BaseModel):
    month: date
    cost_usd: Decimal
    complete: bool


class BacktestSummary(BaseModel):
    horizon_days: int
    n_folds: int
    wape: Decimal
    bias: Decimal
    nominal_coverage: Decimal
    empirical_coverage: Decimal
    naive_wape: Decimal | None
    run_at: datetime


class ForecastOut(BaseModel):
    scope_type: str
    scope_id: UUID
    scope_name: str
    run_id: UUID
    generated_at: datetime
    as_of_date: date
    method_version: str
    granularity: str
    series: list[ForecastSeries]
    history: list[HistoryPoint]
    backtests: list[BacktestSummary]


class AlertOut(BaseModel):
    id: UUID
    detector: str
    severity: str
    status: str
    title: str
    period_start: date
    period_end: date
    estimated_impact_usd: Decimal | None
    vendor: str | None
    team: str | None
    engineer_id: UUID | None
    engineer_name: str | None
    first_detected_at: datetime
    last_detected_at: datetime
    resolved_at: datetime | None
    detail: dict[str, Any]


class AlertsOut(BaseModel):
    alerts: list[AlertOut]
    by_status: dict[str, int]
    by_severity: dict[str, int]
    open_impact_usd: Decimal


class GuidanceOut(BaseModel):
    rule_id: str
    priority: str
    title: str
    message: str
    est_savings_usd_per_30d: Decimal
    evidence: dict[str, Any]


class SpendLine(BaseModel):
    vendor: str
    model: str
    cost_usd: Decimal


class EngineerOut(BaseModel):
    engineer_id: UUID
    name: str
    email: str
    team: str
    is_unallocated: bool
    window: Window
    total_usd: Decimal
    by_model: list[SpendLine]
    daily: list[DayPoint]
    guidance: list[GuidanceOut]
    potential_savings_usd_per_30d: Decimal
    alerts: list[AlertOut]


class SyncRunOut(BaseModel):
    id: UUID
    status: str
    window_start: date
    window_end: date
    started_at: datetime
    finished_at: datetime | None
    pages_fetched: int
    pages_failed: int
    rate_limit_hits: int
    retries: int
    records_upserted: int
    error_message: str | None


class VendorHealthOut(BaseModel):
    vendor: str
    name: str
    status: str
    billing_timezone: str
    expected_lag_hours: int
    lag_hours: Decimal | None
    data_through: datetime | None
    last_success_at: datetime | None
    recent_runs: list[SyncRunOut]


class VendorsHealthOut(BaseModel):
    vendors: list[VendorHealthOut]


class ReconView(BaseModel):
    name: str
    total_usd: Decimal
    diff_usd: Decimal


class ReconciliationOut(BaseModel):
    window: Window
    org_total_usd: Decimal
    unallocated_usd: Decimal
    views: list[ReconView]
    max_abs_diff_usd: Decimal
    tolerance_usd: Decimal
    ok: bool
