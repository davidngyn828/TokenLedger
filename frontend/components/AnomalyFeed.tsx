"use client";
import { useState } from "react";
import { postJson, useApi } from "@/lib/api";
import type { AlertOut, AlertsOut, Severity } from "@/lib/types";
import { usd } from "@/lib/money";
import { Badge, Card, Empty, ErrorBox, Skeleton, fmtDate } from "./ui";

const SEV: Record<Severity, { cls: string; icon: string }> = {
  CRITICAL: { cls: "bg-red-50 text-red-800 ring-red-200", icon: "✕" },
  WARNING: { cls: "bg-amber-50 text-amber-900 ring-amber-200", icon: "▲" },
  INFO: { cls: "bg-sky-50 text-sky-800 ring-sky-200", icon: "i" },
};
const KIND: Record<AlertOut["detector"], { label: string; group: "Anomaly" | "Risk" | "Waste" }> = {
  SPEND_SPIKE: { label: "Spend spike", group: "Anomaly" },
  POOL_EXHAUSTION: { label: "Request pool", group: "Anomaly" },
  BUDGET_RISK: { label: "Budget", group: "Risk" },
  IDLE_SEATS: { label: "Idle seats", group: "Waste" },
};
const TABS = [
  { id: "ACTIVE", label: "Active" },
  { id: "RESOLVED", label: "Resolved" },
  { id: "ALL", label: "All" },
] as const;

function scalar(v: unknown): string | null {
  if (v == null || typeof v === "object") return null;
  const s = String(v);
  return /^-?\d+\.\d{6}$/.test(s) ? usd(s) : s;
}

function Detail({ a }: { a: AlertOut }) {
  const rows = Object.entries(a.detail).map(([k, v]) => [k, scalar(v)] as const).filter(([, v]) => v !== null);
  const seats = Array.isArray(a.detail.seats) ? (a.detail.seats as Array<Record<string, unknown>>) : [];
  return (
    <div className="mt-3 rounded-lg bg-slate-50 p-3 text-xs">
      <dl className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
        {rows.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-3"><dt className="text-slate-500">{k.replace(/_/g, " ")}</dt><dd className="tabular text-right font-medium">{v}</dd></div>
        ))}
      </dl>
      {seats.length > 0 && (
        <details className="mt-2"><summary className="cursor-pointer font-medium">{seats.length} seats</summary>
          <ul className="mt-1 space-y-0.5">{seats.map((s, i) => <li key={i} className="flex justify-between"><span>{String(s.name ?? s.email ?? "seat")}</span><span className="text-slate-500">{s.never_used ? "never used" : `idle ${String(s.idle_days ?? "?")}d`}</span></li>)}</ul>
        </details>
      )}
      <p className="mt-2 text-slate-500">First detected {new Date(a.first_detected_at).toLocaleDateString()} · last confirmed {new Date(a.last_detected_at).toLocaleString()}</p>
    </div>
  );
}

function AlertRow({ a, onAck, busy }: { a: AlertOut; onAck: (id: string) => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const sev = SEV[a.severity], kind = KIND[a.detector];
  const resolved = a.status === "RESOLVED";
  return (
    <li className={`rounded-lg border p-3 ${resolved ? "border-slate-200 bg-slate-50 opacity-80" : "border-slate-200 bg-white"}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge cls={sev.cls}><span aria-hidden className="mr-1">{sev.icon}</span>{a.severity}</Badge>
        <Badge cls="bg-slate-50 text-slate-700 ring-slate-200">{kind.group} · {kind.label}</Badge>
        {a.status !== "OPEN" && <Badge cls="bg-slate-100 text-slate-600 ring-slate-200">{a.status === "ACKNOWLEDGED" ? "✓ Acknowledged" : "Resolved"}</Badge>}
        <span className="ml-auto text-xs text-slate-500">{fmtDate(a.period_start)}{a.period_end !== a.period_start && ` – ${fmtDate(a.period_end)}`}</span>
      </div>
      <p className="mt-2 text-sm font-medium text-slate-900">{a.title}</p>
      <div className="mt-2 flex flex-wrap items-center gap-3 text-xs">
        {a.estimated_impact_usd && (
          <span className="tabular rounded bg-slate-100 px-2 py-0.5 font-semibold">
            {a.detector === "IDLE_SEATS" ? "Wasted" : "Impact"} {usd(a.estimated_impact_usd)}
          </span>
        )}
        <button onClick={() => setOpen((o) => !o)} aria-expanded={open} className="text-slate-600 underline decoration-dotted">{open ? "Hide evidence" : "Evidence"}</button>
        {a.status === "OPEN" && (
          <button disabled={busy} onClick={() => onAck(a.id)} className="rounded border border-slate-300 px-2 py-0.5 font-medium hover:bg-slate-100 disabled:opacity-50">Acknowledge</button>
        )}
      </div>
      {open && <Detail a={a} />}
    </li>
  );
}

export function AnomalyFeed() {
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("ACTIVE");
  const { data, error, loading, reload } = useApi<AlertsOut>(`/alerts?status=${tab}&limit=50`);
  const [busy, setBusy] = useState(false);
  const [ackError, setAckError] = useState<string | null>(null);

  async function ack(id: string) {
    setBusy(true); setAckError(null);
    try { await postJson(`/alerts/${id}/acknowledge`); reload(); }
    catch (e) { setAckError((e as Error).message); }
    finally { setBusy(false); }
  }

  return (
    <Card
      title="Anomaly & Waste Feed"
      subtitle={data && tab === "ACTIVE" ? <>Open impact <b className="tabular text-slate-800">{usd(data.open_impact_usd)}</b> · spikes, budget risk, request-pool exhaustion, idle seats</> : "Spikes, budget risk, request-pool exhaustion, idle seats"}
      right={
        <div role="tablist" className="flex rounded-lg bg-slate-100 p-0.5 text-xs">
          {TABS.map((t) => (
            <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
              className={`rounded-md px-2.5 py-1 font-medium ${tab === t.id ? "bg-white shadow-sm" : "text-slate-600"}`}>{t.label}</button>
          ))}
        </div>
      }
    >
      {ackError && <p role="alert" className="mb-3 text-xs text-red-700">Could not acknowledge: {ackError}</p>}
      {error ? <ErrorBox error={error} onRetry={reload} />
        : loading && !data ? <Skeleton h="h-64" />
        : data && data.alerts.length === 0 ? <Empty>{tab === "ACTIVE" ? "Nothing needs attention right now." : "No alerts in this view."}</Empty>
        : <ul className="max-h-[34rem] space-y-2 overflow-y-auto pr-1">{data?.alerts.map((a) => <AlertRow key={a.id} a={a} onAck={ack} busy={busy} />)}</ul>}
    </Card>
  );
}
