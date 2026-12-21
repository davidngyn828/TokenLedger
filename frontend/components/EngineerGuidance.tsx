"use client";
import { useEffect, useMemo, useState } from "react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useApi } from "@/lib/api";
import type { EngineerOut, EngineerSpend, GuidanceOut } from "@/lib/types";
import { formatMicros, sumMicros, toChartNumber, toMicros, usd, usdCompact } from "@/lib/money";
import { Badge, Card, Empty, ErrorBox, Skeleton, fmtDate } from "./ui";

const PRIO: Record<GuidanceOut["priority"], string> = {
  HIGH: "bg-red-50 text-red-800 ring-red-200",
  MEDIUM: "bg-amber-50 text-amber-900 ring-amber-200",
  LOW: "bg-sky-50 text-sky-800 ring-sky-200",
  INFO: "bg-slate-50 text-slate-700 ring-slate-200",
};

function GuidanceCard({ g }: { g: GuidanceOut }) {
  const [open, setOpen] = useState(false);
  const saves = toMicros(g.est_savings_usd_per_30d) > 0n;
  return (
    <li className="rounded-lg border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge cls={PRIO[g.priority]}>{g.priority}</Badge>
        <h4 className="text-sm font-semibold">{g.title}</h4>
        {saves && (
          <span className="tabular ml-auto rounded bg-emerald-50 px-2 py-0.5 text-xs font-semibold text-emerald-800 ring-1 ring-inset ring-emerald-200">
            Save ≈ {usd(g.est_savings_usd_per_30d)} / 30 days
          </span>
        )}
      </div>
      <p className="mt-2 text-sm leading-relaxed text-slate-700">{g.message}</p>
      <button onClick={() => setOpen((o) => !o)} aria-expanded={open} className="mt-2 text-xs text-slate-600 underline decoration-dotted">
        {open ? "Hide the numbers behind this" : "Show the numbers behind this"}
      </button>
      {open && (
        <dl className="mt-2 grid gap-x-6 gap-y-1 rounded-lg bg-slate-50 p-3 text-xs sm:grid-cols-2">
          {Object.entries(g.evidence).map(([k, v]) => {
            const s = typeof v === "object" ? JSON.stringify(v) : String(v);
            return (
              <div key={k} className="flex justify-between gap-3">
                <dt className="text-slate-500">{k.replace(/_/g, " ")}</dt>
                <dd className="tabular text-right font-medium">{/^-?\d+\.\d{6}$/.test(s) ? usd(s) : s}</dd>
              </div>
            );
          })}
        </dl>
      )}
    </li>
  );
}

function Picker({ list, value, onChange }: { list: EngineerSpend[]; value: string | null; onChange: (id: string) => void }) {
  const [q, setQ] = useState("");
  const shown = useMemo(() => list.filter((e) => (e.name + " " + e.team).toLowerCase().includes(q.toLowerCase())), [list, q]);
  return (
    <div>
      <label className="sr-only" htmlFor="eng-search">Find an engineer</label>
      <input id="eng-search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find an engineer or team…"
        className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500" />
      <ul className="mt-2 max-h-[28rem] overflow-y-auto rounded-lg border border-slate-200" role="listbox" aria-label="Engineers by spend">
        {shown.map((e) => (
          <li key={e.engineer_id} role="option" aria-selected={e.engineer_id === value}>
            <button onClick={() => onChange(e.engineer_id)}
              className={`flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-sm hover:bg-slate-50 ${e.engineer_id === value ? "bg-indigo-50 font-medium" : ""}`}>
              <span className="min-w-0"><span className="block truncate">{e.name}</span><span className="block text-xs text-slate-500">{e.team}</span></span>
              <span className="tabular text-xs text-slate-600">{usd(e.cost_usd, 0)}</span>
            </button>
          </li>
        ))}
        {shown.length === 0 && <li className="p-3 text-xs text-slate-500">No match.</li>}
      </ul>
    </div>
  );
}

export function EngineerGuidanceView({ engineers }: { engineers: EngineerSpend[] }) {
  const [id, setId] = useState<string | null>(null);
  useEffect(() => { if (!id && engineers.length) setId(engineers[0].engineer_id); }, [id, engineers]);
  const { data, error, loading, reload } = useApi<EngineerOut>(id ? `/engineers/${id}` : null);

  const chart = useMemo(() => (data?.daily ?? []).map((d) => ({ label: fmtDate(d.date), v: toChartNumber(d.cost_usd), s: d.cost_usd })), [data]);
  const top = data?.by_model[0];
  const totalMicros = data ? toMicros(data.total_usd) : 0n;
  const modelSum = data ? sumMicros(data.by_model.map((m) => m.cost_usd)) : 0n;

  return (
    <Card title="Engineer Cost Guidance" subtitle="Personal, evidence-backed suggestions. Every saving is computed from this person's own usage and current prices.">
      <div className="grid gap-5 lg:grid-cols-[16rem_1fr]">
        <Picker list={engineers} value={id} onChange={setId} />
        <div className="min-w-0">
          {error ? <ErrorBox error={error} onRetry={reload} />
            : !data ? (loading ? <Skeleton h="h-96" /> : <Empty>Pick an engineer.</Empty>)
            : (
              <div className={loading ? "opacity-60 transition-opacity" : ""}>
                <div className="flex flex-wrap items-end justify-between gap-3">
                  <div>
                    <h3 className="text-lg font-semibold">{data.name}</h3>
                    <p className="text-xs text-slate-500">
                      {data.is_unallocated ? "Spend that could not be attributed to a person" : `${data.team} · ${data.email}`} · {fmtDate(data.window.start)} – {fmtDate(data.window.end)}
                    </p>
                  </div>
                  <div className="flex gap-5 text-right">
                    <div><p className="text-xs text-slate-500">Spend (30 days)</p><p className="tabular text-xl font-semibold">{usd(data.total_usd)}</p></div>
                    <div><p className="text-xs text-slate-500">Potential savings / 30 days</p><p className="tabular text-xl font-semibold text-emerald-700">{usd(data.potential_savings_usd_per_30d)}</p></div>
                  </div>
                </div>

                {data.is_unallocated && (
                  <p className="mt-3 rounded-lg bg-amber-50 p-3 text-xs text-amber-900 ring-1 ring-inset ring-amber-200">
                    This is the explicit <b>UNALLOCATED</b> bucket (contractors, departed users, CI keys). It is included in every org total; fixing identity mapping moves it to real owners.
                  </p>
                )}

                <div className="mt-4 h-40" role="img" aria-label="Daily spend for the last 30 days">
                  <ResponsiveContainer width="100%" height="100%">
                    <AreaChart data={chart} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
                      <XAxis dataKey="label" tick={{ fontSize: 10 }} tickLine={false} interval={4} />
                      <YAxis tickFormatter={(v: number) => usdCompact(String(v))} tick={{ fontSize: 10 }} tickLine={false} axisLine={false} width={44} />
                      <Tooltip formatter={(_v, _n, p) => [usd((p.payload as { s: string }).s), "Spend"]} />
                      <Area dataKey="v" stroke="#4338ca" fill="#6366f1" fillOpacity={0.2} isAnimationActive={false} />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>

                <h4 className="mt-5 text-xs font-semibold uppercase tracking-wide text-slate-500">What to do</h4>
                {data.guidance.length === 0
                  ? <p className="mt-2 rounded-lg bg-emerald-50 p-3 text-sm text-emerald-900 ring-1 ring-inset ring-emerald-200">✓ Nothing to flag — usage looks efficient{top ? `, mostly ${top.model}` : ""}.</p>
                  : <ul className="mt-2 space-y-3">{data.guidance.map((g) => <GuidanceCard key={g.rule_id} g={g} />)}</ul>}

                <h4 className="mt-5 text-xs font-semibold uppercase tracking-wide text-slate-500">Where the money went</h4>
                <ul className="mt-2 space-y-1.5">
                  {data.by_model.slice(0, 6).map((m) => {
                    const share = totalMicros === 0n ? 0 : Number((toMicros(m.cost_usd) * 1000n) / totalMicros) / 10;
                    return (
                      <li key={m.vendor + m.model} className="text-xs">
                        <div className="flex justify-between">
                          <span>{m.model} <span className="text-slate-400">· {m.vendor.replace("_", " ")}</span></span>
                          <span className="tabular">{usd(m.cost_usd)} <span className="text-slate-400">({share.toFixed(1)}%)</span></span>
                        </div>
                        <div className="mt-0.5 h-1.5 rounded bg-slate-100"><div className="h-1.5 rounded bg-indigo-500" style={{ width: `${Math.max(share, 0.5)}%` }} /></div>
                      </li>
                    );
                  })}
                </ul>
                <p className="tabular mt-2 text-right text-[11px] text-slate-400">
                  Models sum to {formatMicros(modelSum, 6)}{modelSum === totalMicros ? " = total ✓" : " ≠ total ✕"}
                </p>
              </div>
            )}
        </div>
      </div>
    </Card>
  );
}
