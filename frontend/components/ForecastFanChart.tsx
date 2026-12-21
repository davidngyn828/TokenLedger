"use client";
import { useMemo, useState } from "react";
import { Area, Bar, CartesianGrid, Cell, ComposedChart, Legend, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApi } from "@/lib/api";
import type { BacktestSummary, ForecastOut } from "@/lib/types";
import { toChartNumber, usd, usdCompact } from "@/lib/money";
import { Card, Empty, ErrorBox, Skeleton, fmtMonth } from "./ui";

const COMPONENTS = [
  { id: "TOTAL", label: "Total" },
  { id: "VARIABLE", label: "Usage (variable)" },
  { id: "SEAT_BASELINE", label: "Seats (baseline)" },
] as const;

interface Row {
  key: string; label: string;
  actual?: number; actualComplete?: boolean; actualStr?: string;
  p10?: number; band?: number; p50?: number; p10s?: string; p50s?: string; p90s?: string;
}

function Tip({ active, payload }: { active?: boolean; payload?: Array<{ payload: Row }> }) {
  if (!active || !payload?.length) return null;
  const r = payload[0].payload;
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3 text-xs shadow-md">
      <p className="font-semibold">{r.label}</p>
      {r.actualStr && <p className="tabular mt-1">Actual: <b>{usd(r.actualStr)}</b>{r.actualComplete === false && <span className="text-slate-500"> (partial month)</span>}</p>}
      {r.p50s && (
        <dl className="tabular mt-1 space-y-0.5">
          <div className="flex justify-between gap-6"><dt className="text-slate-500">P90 (high)</dt><dd>{usd(r.p90s)}</dd></div>
          <div className="flex justify-between gap-6"><dt className="font-medium">P50 (expected)</dt><dd className="font-semibold">{usd(r.p50s)}</dd></div>
          <div className="flex justify-between gap-6"><dt className="text-slate-500">P10 (low)</dt><dd>{usd(r.p10s)}</dd></div>
        </dl>
      )}
    </div>
  );
}

function Backtest({ b }: { b: BacktestSummary }) {
  const wape = Number(b.wape), naive = b.naive_wape == null ? null : Number(b.naive_wape);
  const better = naive != null && wape < naive;
  return (
    <li className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
      <p className="font-semibold text-slate-800">{b.horizon_days}-day horizon · {b.n_folds} walk-forward folds</p>
      <p className="mt-1 text-slate-600">
        Error (WAPE) <b className="tabular">{(wape * 100).toFixed(1)}%</b>
        {naive != null && <> vs seasonal-naive <b className="tabular">{(naive * 100).toFixed(1)}%</b> — {better ? "beats" : "does not beat"} the naive baseline</>}.
      </p>
      <p className="text-slate-600">
        The 80% band actually contained <b className="tabular">{(Number(b.empirical_coverage) * 100).toFixed(0)}%</b> of outcomes
        {Number(b.empirical_coverage) < Number(b.nominal_coverage) - 0.05 && " — the band is optimistic (too narrow)"}.
      </p>
    </li>
  );
}

export function ForecastFanChart() {
  const { data, error, loading, reload } = useApi<ForecastOut>("/forecast?granularity=MONTH");
  const [comp, setComp] = useState<string>("TOTAL");

  const rows = useMemo<Row[]>(() => {
    if (!data) return [];
    const out: Row[] = [];
    if (comp === "TOTAL") {
      for (const h of data.history) {
        out.push({ key: h.month, label: fmtMonth(h.month), actual: toChartNumber(h.cost_usd), actualStr: h.cost_usd, actualComplete: h.complete });
      }
    }
    const s = data.series.find((x) => x.component === comp);
    for (const p of s?.points ?? []) {
      const p10 = toChartNumber(p.p10_usd), p90 = toChartNumber(p.p90_usd);
      out.push({ key: p.period, label: fmtMonth(p.period), p10, band: p90 - p10, p50: toChartNumber(p.p50_usd), p10s: p.p10_usd, p50s: p.p50_usd, p90s: p.p90_usd });
    }
    return out;
  }, [data, comp]);

  const firstForecast = rows.find((r) => r.p50 !== undefined)?.label;

  return (
    <Card
      title="12-Month Spend Forecast"
      subtitle={data ? `${data.scope_name} · generated from data through ${data.as_of_date} · method ${data.method_version}` : "Probabilistic forecast with an honest uncertainty band"}
      right={
        <div role="tablist" aria-label="Forecast component" className="flex rounded-lg bg-slate-100 p-0.5 text-xs">
          {COMPONENTS.map((c) => (
            <button key={c.id} role="tab" aria-selected={comp === c.id} onClick={() => setComp(c.id)}
              className={`rounded-md px-2.5 py-1 font-medium ${comp === c.id ? "bg-white shadow-sm" : "text-slate-600 hover:text-slate-900"}`}>{c.label}</button>
          ))}
        </div>
      }
    >
      {error ? (
        error.status === 404 ? <Empty>No forecast has been generated yet. Run <code>make forecast</code>.</Empty> : <ErrorBox error={error} onRetry={reload} />
      ) : loading && !data ? (
        <Skeleton h="h-80" />
      ) : data ? (
        <>
          <div className="h-80" role="img" aria-label="Monthly actual spend followed by a 12-month forecast fan from 10th to 90th percentile">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
                <XAxis dataKey="label" tick={{ fontSize: 11 }} tickLine={false} interval={1} />
                <YAxis tickFormatter={(v: number) => usdCompact(String(v))} tick={{ fontSize: 11 }} tickLine={false} axisLine={false} width={52} />
                <Tooltip content={<Tip />} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                <Bar dataKey="actual" name="Actual (lighter = partial month)" fill="#475569" barSize={22} radius={[3, 3, 0, 0]} isAnimationActive={false}>
                  {rows.map((r) => <Cell key={r.key} fill="#475569" fillOpacity={r.actualComplete === false ? 0.35 : 1} />)}
                </Bar>
                <Area dataKey="p10" stackId="fan" stroke="none" fill="transparent" legendType="none" isAnimationActive={false} />
                <Area dataKey="band" stackId="fan" name="P10–P90 range" stroke="none" fill="#6366f1" fillOpacity={0.22} isAnimationActive={false} />
                <Line dataKey="p50" name="P50 (expected)" stroke="#4338ca" strokeWidth={2.5} dot={{ r: 2.5 }} isAnimationActive={false} connectNulls />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <p className="mt-2 text-xs text-slate-500">
            Forecast starts at {firstForecast}. The band is empirical — resampled from this org's own history, including its spikes — not a fitted normal curve.
          </p>
          {data.backtests.length > 0 ? (
            <div className="mt-4">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">How well has this method actually done? (walk-forward backtest)</h3>
              <ul className="mt-2 grid gap-3 md:grid-cols-2">{data.backtests.map((b) => <Backtest key={b.horizon_days} b={b} />)}</ul>
            </div>
          ) : (
            <p className="mt-3 text-xs text-slate-500">No backtest on record for this scope. Run <code>make backtest</code>.</p>
          )}
        </>
      ) : null}
    </Card>
  );
}
