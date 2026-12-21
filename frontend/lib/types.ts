// Mirrors backend/app/api/models.py. Money and ratios are decimal STRINGS on purpose.
export type VendorStatus = "HEALTHY" | "DEGRADED" | "STALE" | "FAILED";

export interface VendorFreshness {
  vendor: string;
  status: VendorStatus;
  last_success_at: string | null;
  data_through: string | null;
  lag_hours: string | null;
  expected_lag_hours: number;
}
export interface DataFreshness {
  as_of: string;
  overall_status: VendorStatus;
  vendors: VendorFreshness[];
}
export interface Envelope<T> {
  data: T;
  data_freshness: DataFreshness;
}
export interface ApiErrorBody {
  error: { status: number; message: string };
  data_freshness: DataFreshness;
}

export interface Window { start: string; end: string; days: number }
export interface VendorSpend { vendor: string; name: string; cost_usd: string; share: string }
export interface TeamSpend { team_id: string; name: string; is_system: boolean; cost_usd: string; share: string }
export interface DayPoint { date: string; cost_usd: string }
export interface EngineerSpend { engineer_id: string; name: string; team: string; is_unallocated: boolean; cost_usd: string }
export interface BudgetStatus {
  scope_type: string; name: string; month: string;
  budget_usd: string; mtd_usd: string; projected_usd: string;
  status: "BREACHED" | "PROJECTED_OVER" | "NEAR_LIMIT" | "ON_TRACK";
}
export interface Overview {
  window: Window; total_usd: string; previous_total_usd: string; change_pct: string | null;
  unallocated_usd: string; unallocated_share: string;
  by_vendor: VendorSpend[]; by_team: TeamSpend[]; daily: DayPoint[];
  top_engineers: EngineerSpend[]; budgets: BudgetStatus[]; breakdowns_reconcile: boolean;
}

export interface ForecastPoint { period: string; p10_usd: string; p50_usd: string; p90_usd: string }
export interface ForecastSeries { component: "TOTAL" | "VARIABLE" | "SEAT_BASELINE" | string; points: ForecastPoint[] }
export interface HistoryPoint { month: string; cost_usd: string; complete: boolean }
export interface BacktestSummary {
  horizon_days: number; n_folds: number; wape: string; bias: string;
  nominal_coverage: string; empirical_coverage: string; naive_wape: string | null; run_at: string;
}
export interface ForecastOut {
  scope_type: string; scope_id: string; scope_name: string; run_id: string; generated_at: string;
  as_of_date: string; method_version: string; granularity: string;
  series: ForecastSeries[]; history: HistoryPoint[]; backtests: BacktestSummary[];
}

export type Severity = "CRITICAL" | "WARNING" | "INFO";
export interface AlertOut {
  id: string; detector: "SPEND_SPIKE" | "BUDGET_RISK" | "POOL_EXHAUSTION" | "IDLE_SEATS";
  severity: Severity; status: "OPEN" | "ACKNOWLEDGED" | "RESOLVED"; title: string;
  period_start: string; period_end: string; estimated_impact_usd: string | null;
  vendor: string | null; team: string | null; engineer_id: string | null; engineer_name: string | null;
  first_detected_at: string; last_detected_at: string; resolved_at: string | null;
  detail: Record<string, unknown>;
}
export interface AlertsOut {
  alerts: AlertOut[]; by_status: Record<string, number>; by_severity: Record<string, number>; open_impact_usd: string;
}

export interface GuidanceOut {
  rule_id: string; priority: "HIGH" | "MEDIUM" | "LOW" | "INFO"; title: string; message: string;
  est_savings_usd_per_30d: string; evidence: Record<string, unknown>;
}
export interface SpendLine { vendor: string; model: string; cost_usd: string }
export interface EngineerOut {
  engineer_id: string; name: string; email: string; team: string; is_unallocated: boolean;
  window: Window; total_usd: string; by_model: SpendLine[]; daily: DayPoint[];
  guidance: GuidanceOut[]; potential_savings_usd_per_30d: string; alerts: AlertOut[];
}

export interface SyncRunOut {
  id: string; status: string; window_start: string; window_end: string; started_at: string;
  finished_at: string | null; pages_fetched: number; pages_failed: number; rate_limit_hits: number;
  retries: number; records_upserted: number; error_message: string | null;
}
export interface VendorHealthOut {
  vendor: string; name: string; status: VendorStatus; billing_timezone: string;
  expected_lag_hours: number; lag_hours: string | null; data_through: string | null;
  last_success_at: string | null; recent_runs: SyncRunOut[];
}
export interface VendorsHealthOut { vendors: VendorHealthOut[] }

export interface ReconView { name: string; total_usd: string; diff_usd: string }
export interface ReconciliationOut {
  window: Window; org_total_usd: string; unallocated_usd: string; views: ReconView[];
  max_abs_diff_usd: string; tolerance_usd: string; ok: boolean;
}
