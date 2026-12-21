import type { ReactNode } from "react";
import type { ApiError } from "@/lib/api";
import type { VendorStatus } from "@/lib/types";

export function Card({ title, subtitle, right, children, className = "" }: {
  title: string; subtitle?: ReactNode; right?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-xl border border-slate-200 bg-white shadow-sm ${className}`}>
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 px-5 py-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">{title}</h2>
          {subtitle && <p className="mt-0.5 text-xs text-slate-500">{subtitle}</p>}
        </div>
        {right}
      </header>
      <div className="p-5">{children}</div>
    </section>
  );
}

/** Status is always shown as icon + word, never colour alone. */
export const STATUS_STYLE: Record<VendorStatus, { icon: string; cls: string; label: string }> = {
  HEALTHY: { icon: "●", cls: "bg-emerald-50 text-emerald-800 ring-emerald-200", label: "Healthy" },
  DEGRADED: { icon: "▲", cls: "bg-amber-50 text-amber-900 ring-amber-200", label: "Degraded" },
  STALE: { icon: "◷", cls: "bg-orange-50 text-orange-900 ring-orange-200", label: "Stale" },
  FAILED: { icon: "✕", cls: "bg-red-50 text-red-800 ring-red-200", label: "Failed" },
};

export function StatusPill({ status }: { status: VendorStatus }) {
  const s = STATUS_STYLE[status];
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${s.cls}`}>
      <span aria-hidden>{s.icon}</span>
      {s.label}
    </span>
  );
}

export function Badge({ children, cls }: { children: ReactNode; cls: string }) {
  return <span className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide ring-1 ring-inset ${cls}`}>{children}</span>;
}

export function Skeleton({ h = "h-40" }: { h?: string }) {
  return <div className={`${h} animate-pulse rounded-lg bg-slate-100`} aria-busy="true" />;
}

export function ErrorBox({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  return (
    <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">
      <p className="font-medium">{error.status ? `The API returned ${error.status}` : "The API is unreachable"}</p>
      <p className="mt-1 text-red-700">{error.message}</p>
      {onRetry && (
        <button onClick={onRetry} className="mt-2 rounded border border-red-300 bg-white px-2 py-1 text-xs font-medium hover:bg-red-100">Retry</button>
      )}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="rounded-lg border border-dashed border-slate-200 p-6 text-center text-sm text-slate-500">{children}</p>;
}

export function Kpi({ label, value, hint, tone = "" }: { label: string; value: string; hint?: ReactNode; tone?: string }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <p className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</p>
      <p className={`tabular mt-1 text-2xl font-semibold ${tone}`}>{value}</p>
      {hint && <p className="mt-1 text-xs text-slate-500">{hint}</p>}
    </div>
  );
}

export function fmtDate(iso: string): string {
  return new Date(iso + (iso.length === 10 ? "T00:00:00Z" : "")).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}
export function fmtMonth(iso: string): string {
  return new Date(iso + "T00:00:00Z").toLocaleDateString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
}
export function fmtDateTime(iso: string | null): string {
  if (!iso) return "never";
  return new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC", timeZoneName: "short" });
}
