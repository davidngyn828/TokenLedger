"use client";
import { useEffect, useState } from "react";
import { AnomalyFeed } from "@/components/AnomalyFeed";
import { EngineerGuidanceView } from "@/components/EngineerGuidance";
import { ForecastFanChart } from "@/components/ForecastFanChart";
import { HealthBanner } from "@/components/HealthBanner";
import { OverviewSection } from "@/components/OverviewSection";
import { ReconciliationBadge } from "@/components/ReconciliationBadge";
import { useApi } from "@/lib/api";
import type { Overview } from "@/lib/types";

const RANGES = [7, 30, 90] as const;

function addDays(iso: string, n: number) {
  const d = new Date(iso + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

export default function Dashboard() {
  const [days, setDays] = useState<(typeof RANGES)[number]>(30);
  // The API decides what "latest day" means (it knows vendor lag); we learn it from the first response.
  const [end, setEnd] = useState<string | null>(null);
  const ov = useApi<Overview>(end ? `/overview?start=${addDays(end, -(days - 1))}&end=${end}&top=200` : "/overview?top=200");
  useEffect(() => { if (!end && ov.data) setEnd(ov.data.window.end); }, [end, ov.data]);

  const win = ov.data?.window;
  return (
    <>
      <HealthBanner />
      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold tracking-tight">TokenLedger</h1>
            <p className="text-sm text-slate-500">GitHub Copilot · Cursor · Claude Code — one reconciled ledger</p>
          </div>
          <div className="flex items-center gap-3">
            <div role="group" aria-label="Date range" className="flex rounded-lg bg-slate-200/60 p-0.5 text-xs">
              {RANGES.map((r) => (
                <button key={r} onClick={() => setDays(r)} aria-pressed={days === r}
                  className={`rounded-md px-2.5 py-1 font-medium ${days === r ? "bg-white shadow-sm" : "text-slate-600"}`}>{r}d</button>
              ))}
            </div>
            <ReconciliationBadge start={win?.start} end={win?.end} />
          </div>
        </header>

        <OverviewSection data={ov.data} error={ov.error} loading={ov.loading} reload={ov.reload} />
        <ForecastFanChart />
        <AnomalyFeed />
        <EngineerGuidanceView engineers={ov.data?.top_engineers ?? []} />
        <footer className="pb-8 pt-2 text-center text-xs text-slate-400">
          All dollar figures come from one normalized fact table: shown to the cent, stored to the micro-dollar.
        </footer>
      </main>
    </>
  );
}
