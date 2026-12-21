"use client";
import { useState } from "react";
import { useApi } from "@/lib/api";
import type { ReconciliationOut } from "@/lib/types";
import { usd } from "@/lib/money";
import { fmtDate } from "./ui";

const VIEW_LABEL: Record<string, string> = {
  team: "By team", vendor: "By vendor", engineer: "By engineer", day: "By day", model: "By model", category: "By cost category",
};

/** Verification badge: six independent breakdowns, each summed from daily_spend_facts, must equal the org total. */
export function ReconciliationBadge({ start, end }: { start?: string; end?: string }) {
  const q = start && end ? `?start=${start}&end=${end}` : "";
  const { data, error, loading } = useApi<ReconciliationOut>(`/reconciliation${q}`);
  const [open, setOpen] = useState(false);

  if (error) {
    return <span role="alert" className="rounded-full bg-red-50 px-3 py-1 text-xs font-medium text-red-800 ring-1 ring-red-200">✕ Reconciliation unavailable</span>;
  }
  if (!data) {
    return <span className="rounded-full bg-slate-100 px-3 py-1 text-xs text-slate-500">{loading ? "Verifying…" : "—"}</span>;
  }
  const ok = data.ok;
  return (
    <div className="relative">
      <button
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-haspopup="dialog"
        className={`rounded-full px-3 py-1 text-xs font-semibold ring-1 ring-inset ${ok ? "bg-emerald-50 text-emerald-800 ring-emerald-200 hover:bg-emerald-100" : "bg-red-50 text-red-800 ring-red-300 hover:bg-red-100"}`}
      >
        {ok ? "✓ Reconciled" : "✕ Does not reconcile"}
        <span className="tabular ml-2 font-normal opacity-80">Δ {usd(data.max_abs_diff_usd, 6)}</span>
      </button>
      {open && (
        <div role="dialog" aria-label="Reconciliation detail" className="absolute right-0 z-20 mt-2 w-[26rem] max-w-[90vw] rounded-xl border border-slate-200 bg-white p-4 text-xs shadow-lg">
          <p className="font-semibold text-slate-900">
            {ok ? "Every breakdown equals the org total" : "Breakdowns disagree — do not trust these totals"}
          </p>
          <p className="mt-1 text-slate-500">
            {fmtDate(data.window.start)} – {fmtDate(data.window.end)} · tolerance {usd(data.tolerance_usd, 6)}
          </p>
          <table className="tabular mt-3 w-full">
            <thead className="text-left text-slate-500"><tr><th className="py-1 font-medium">View</th><th className="py-1 text-right font-medium">Total</th><th className="py-1 text-right font-medium">Diff</th></tr></thead>
            <tbody>
              <tr className="border-t border-slate-100 font-semibold"><td className="py-1">Org total</td><td className="py-1 text-right">{usd(data.org_total_usd, 6)}</td><td /></tr>
              {data.views.map((v) => {
                const bad = v.diff_usd !== "0.000000";
                return (
                  <tr key={v.name} className="border-t border-slate-100">
                    <td className="py-1">{VIEW_LABEL[v.name] ?? v.name}</td>
                    <td className="py-1 text-right">{usd(v.total_usd, 6)}</td>
                    <td className={`py-1 text-right ${bad ? "font-semibold text-red-700" : "text-emerald-700"}`}>{bad ? "✕ " : "✓ "}{usd(v.diff_usd, 6)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className="mt-3 text-slate-500">
            Includes {usd(data.unallocated_usd)} of unattributed usage held under <b>UNALLOCATED</b> — shown, never dropped.
          </p>
        </div>
      )}
    </div>
  );
}
