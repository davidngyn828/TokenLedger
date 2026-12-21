"use client";
import { Card, Empty, ErrorBox, Kpi, Skeleton, fmtDate } from "./ui";
import type { ApiError } from "@/lib/api";
import type { BudgetStatus, Overview } from "@/lib/types";
import { toMicros, usd } from "@/lib/money";

const BUDGET: Record<BudgetStatus["status"], { cls: string; label: string; icon: string }> = {
  BREACHED: { cls: "bg-red-50 text-red-800 ring-red-200", label: "Over budget", icon: "✕" },
  PROJECTED_OVER: { cls: "bg-amber-50 text-amber-900 ring-amber-200", label: "Projected over", icon: "▲" },
  NEAR_LIMIT: { cls: "bg-yellow-50 text-yellow-900 ring-yellow-200", label: "Near limit", icon: "▲" },
  ON_TRACK: { cls: "bg-emerald-50 text-emerald-800 ring-emerald-200", label: "On track", icon: "✓" },
};

function Bars({ rows }: { rows: Array<{ key: string; name: string; cost: string; share: string; muted?: boolean }> }) {
  return (
    <ul className="space-y-2">
      {rows.map((r) => (
        <li key={r.key} className="text-sm">
          <div className="flex justify-between"><span className={r.muted ? "italic text-amber-800" : ""}>{r.name}</span><span className="tabular">{usd(r.cost)} <span className="text-xs text-slate-400">{(Number(r.share) * 100).toFixed(1)}%</span></span></div>
          <div className="mt-1 h-1.5 rounded bg-slate-100"><div className={`h-1.5 rounded ${r.muted ? "bg-amber-500" : "bg-indigo-500"}`} style={{ width: `${Math.max(Number(r.share) * 100, 0.5)}%` }} /></div>
        </li>
      ))}
    </ul>
  );
}

function Budget({ b }: { b: BudgetStatus }) {
  const s = BUDGET[b.status];
  const cap = toMicros(b.budget_usd);
  const mtd = cap === 0n ? 0 : Number((toMicros(b.mtd_usd) * 1000n) / cap) / 10;
  const proj = cap === 0n ? 0 : Number((toMicros(b.projected_usd) * 1000n) / cap) / 10;
  return (
    <li className="rounded-lg border border-slate-200 p-3 text-xs">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium">{b.name}</p>
        <span className={`rounded px-1.5 py-0.5 font-semibold ring-1 ring-inset ${s.cls}`}><span aria-hidden>{s.icon} </span>{s.label}</span>
      </div>
      <div className="relative mt-2 h-2 rounded bg-slate-100" role="img" aria-label={`${mtd.toFixed(0)}% spent, ${proj.toFixed(0)}% projected`}>
        <div className="absolute inset-y-0 left-0 rounded bg-indigo-200" style={{ width: `${Math.min(proj, 100)}%` }} />
        <div className="absolute inset-y-0 left-0 rounded bg-indigo-600" style={{ width: `${Math.min(mtd, 100)}%` }} />
      </div>
      <p className="tabular mt-1.5 text-slate-600">{usd(b.mtd_usd, 0)} spent · {usd(b.projected_usd, 0)} projected · {usd(b.budget_usd, 0)} budget</p>
    </li>
  );
}

export function OverviewSection({ data, error, loading, reload }: { data: Overview | null; error: ApiError | null; loading: boolean; reload: () => void }) {
  if (error && !data) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return loading ? <Skeleton h="h-72" /> : <Empty>No data.</Empty>;
  const change = data.change_pct == null ? null : Number(data.change_pct);
  return (
    <div className={loading ? "opacity-60 transition-opacity" : ""}>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi label={`Total spend · ${data.window.days} days`} value={usd(data.total_usd)} hint={`${fmtDate(data.window.start)} – ${fmtDate(data.window.end)}`} />
        <Kpi label="vs previous period" value={change == null ? "–" : `${change > 0 ? "▲" : change < 0 ? "▼" : ""} ${Math.abs(change).toFixed(1)}%`}
          tone={change != null && change > 10 ? "text-red-700" : ""} hint={`Previous: ${usd(data.previous_total_usd)}`} />
        <Kpi label="Unallocated" value={usd(data.unallocated_usd)} tone={toMicros(data.unallocated_usd) > 0n ? "text-amber-800" : ""}
          hint={`${(Number(data.unallocated_share) * 100).toFixed(1)}% of spend has no owner yet`} />
        <Kpi label="Breakdowns agree" value={data.breakdowns_reconcile ? "✓ Yes" : "✕ No"} tone={data.breakdowns_reconcile ? "text-emerald-700" : "text-red-700"} hint="vendor, team and daily sums = total, exactly" />
      </div>
      <div className="mt-4 grid items-start gap-4 lg:grid-cols-3">
        <Card title="By vendor"><Bars rows={data.by_vendor.map((v) => ({ key: v.vendor, name: v.name, cost: v.cost_usd, share: v.share }))} /></Card>
        <Card title="By team"><Bars rows={data.by_team.map((t) => ({ key: t.team_id, name: t.name, cost: t.cost_usd, share: t.share, muted: t.is_system }))} /></Card>
        <Card title="Budgets this month" subtitle="Projection = month-to-date + 14-day run-rate × days left">
          {data.budgets.length ? <ul className="space-y-2">{data.budgets.map((b) => <Budget key={b.scope_type + b.name} b={b} />)}</ul> : <Empty>No budgets configured.</Empty>}
        </Card>
      </div>
    </div>
  );
}
