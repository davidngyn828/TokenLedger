"use client";
import { useState } from "react";
import { useApi } from "@/lib/api";
import type { VendorHealthOut, VendorsHealthOut, VendorStatus } from "@/lib/types";
import { StatusPill, STATUS_STYLE, fmtDateTime } from "./ui";

const HEADLINE: Record<VendorStatus, string> = {
  HEALTHY: "All vendor feeds are healthy. Numbers below are complete up to each vendor's reporting lag.",
  DEGRADED: "A vendor feed is degraded. Recent numbers may be incomplete.",
  STALE: "A vendor feed is stale. Recent spend is under-reported until it catches up.",
  FAILED: "A vendor feed is failing. Spend for that vendor stops at its last good sync — treat recent totals as a floor.",
};
const BAR: Record<VendorStatus, string> = {
  HEALTHY: "border-emerald-200 bg-emerald-50",
  DEGRADED: "border-amber-200 bg-amber-50",
  STALE: "border-orange-200 bg-orange-50",
  FAILED: "border-red-300 bg-red-50",
};

function lag(v: VendorHealthOut) {
  if (v.lag_hours == null) return "no data yet";
  return `${Number(v.lag_hours).toFixed(0)}h behind (expected ≤ ${v.expected_lag_hours}h)`;
}

export function HealthBanner() {
  const { data, freshness, error, reload } = useApi<VendorsHealthOut>("/health/vendors?runs=3", 60_000);
  const [open, setOpen] = useState(false);

  // If we cannot even reach the API, say so loudly: silence would look like "healthy".
  const overall: VendorStatus = error && !freshness ? "FAILED" : (freshness?.overall_status ?? "HEALTHY");
  const headline = error && !freshness ? "Cannot reach the TokenLedger API. Nothing on this page is current." : HEADLINE[overall];

  return (
    <div role="status" aria-live="polite" className={`sticky top-0 z-30 border-b ${BAR[overall]}`}>
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 text-sm">
        <StatusPill status={overall} />
        <p className="min-w-0 flex-1 text-slate-800">{headline}</p>
        <ul className="flex flex-wrap items-center gap-2">
          {(freshness?.vendors ?? []).map((v) => (
            <li key={v.vendor} className="flex items-center gap-1.5 rounded-md bg-white/70 px-2 py-1 text-xs ring-1 ring-slate-200">
              <span aria-hidden className={STATUS_STYLE[v.status].cls.split(" ")[1]}>{STATUS_STYLE[v.status].icon}</span>
              <span className="font-medium">{v.vendor.replace("_", " ")}</span>
              <span className="tabular text-slate-500">{v.lag_hours ? `${Number(v.lag_hours).toFixed(0)}h` : "–"}</span>
              <span className="sr-only">{STATUS_STYLE[v.status].label}</span>
            </li>
          ))}
        </ul>
        <button onClick={() => setOpen((o) => !o)} aria-expanded={open} className="text-xs font-medium text-slate-700 underline decoration-dotted">
          {open ? "Hide sync detail" : "Sync detail"}
        </button>
      </div>
      {open && (
        <div className="border-t border-slate-200 bg-white/80">
          <div className="mx-auto grid max-w-7xl gap-4 px-4 py-3 md:grid-cols-3">
            {error && <p className="text-xs text-red-700">{error.message} <button onClick={reload} className="underline">retry</button></p>}
            {(data?.vendors ?? []).map((v) => (
              <div key={v.vendor} className="rounded-lg border border-slate-200 bg-white p-3 text-xs">
                <div className="flex items-center justify-between">
                  <p className="font-semibold">{v.name}</p>
                  <StatusPill status={v.status} />
                </div>
                <dl className="mt-2 space-y-1 text-slate-600">
                  <div className="flex justify-between"><dt>Data through</dt><dd className="tabular">{fmtDateTime(v.data_through)}</dd></div>
                  <div className="flex justify-between"><dt>Lag</dt><dd>{lag(v)}</dd></div>
                  <div className="flex justify-between"><dt>Last good sync</dt><dd className="tabular">{fmtDateTime(v.last_success_at)}</dd></div>
                  <div className="flex justify-between"><dt>Vendor clock</dt><dd>{v.billing_timezone}</dd></div>
                </dl>
                <p className="mt-2 font-medium text-slate-700">Recent syncs</p>
                <ul className="mt-1 space-y-0.5">
                  {v.recent_runs.map((r) => (
                    <li key={r.id} className="flex items-baseline justify-between gap-2" title={r.error_message ?? undefined}>
                      <span className={r.status === "SUCCEEDED" ? "text-emerald-700" : "text-red-700"}>{r.status === "SUCCEEDED" ? "✓" : "✕"} {r.status.toLowerCase()}</span>
                      <span className="tabular text-slate-500">{r.retries} retries · {r.rate_limit_hits}×429 · {fmtDateTime(r.started_at)}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
