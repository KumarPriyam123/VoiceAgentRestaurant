"use client";

import { useEffect, useState } from "react";

import { formatInr, formatMs } from "@/staff/kitchen-state";

interface StageLatency {
  n: number;
  p50: number | null;
  p95: number | null;
}

interface EvalSuite {
  suite: string;
  file: string;
  created_at: string;
  audio_label: string;
  metrics: Record<string, string | number | null>;
}

interface DashboardPayload {
  business_date: string;
  orders_today: number;
  by_status: Record<string, number>;
  paid_orders_today: number;
  test_revenue_paise_today: number;
  gross_orders_paise_today: number;
  calls_today: number;
  latency_ms: Record<string, StageLatency>;
  evals: {
    asr: EvalSuite | null;
    menu_search: EvalSuite | null;
    agent: EvalSuite | null;
    voice: EvalSuite | null;
  };
}

const STAGE_LABELS: Record<string, string> = {
  stt_ms: "STT (incl. endpointing)",
  llm_first_text_ms: "Agent first sentence",
  tts_first_audio_ms: "TTS first audio",
  first_audio_played_ms: "Browser playback start",
};

function EvalCard({ title, suite }: { title: string; suite: EvalSuite | null }) {
  return (
    <div className="rounded-2xl border border-zinc-800 bg-zinc-900 p-4">
      <div className="flex items-start justify-between gap-2">
        <h3 className="text-base font-bold text-white">{title}</h3>
        {suite && (
          <span className="rounded-full bg-amber-500/20 px-2.5 py-0.5 text-[11px] font-semibold text-amber-300">
            {suite.audio_label}
          </span>
        )}
      </div>
      {!suite ? (
        <p className="mt-3 text-sm text-zinc-500">Not run yet — no committed results file.</p>
      ) : (
        <div className="mt-3 space-y-2 text-sm">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5">
            {Object.entries(suite.metrics).map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-zinc-400">{k.replaceAll("_", " ")}</dt>
                <dd className="text-right font-semibold text-zinc-100">{v === null ? "—" : String(v)}</dd>
              </div>
            ))}
          </dl>
          <p className="pt-1 text-xs text-zinc-500">
            {suite.file} · {new Date(suite.created_at).toLocaleDateString("en-IN")}
          </p>
        </div>
      )}
    </div>
  );
}

export function OwnerDashboard() {
  const [data, setData] = useState<DashboardPayload | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/staff/dashboard", { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Dashboard load failed (HTTP ${res.status})`);
        setData((await res.json()) as DashboardPayload);
      })
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : "Could not load dashboard.");
      });
  }, []);

  if (error) {
    return (
      <div role="alert" className="rounded-xl border border-rose-500/50 bg-rose-950/60 p-4 text-rose-200">
        {error}
      </div>
    );
  }
  if (!data) {
    return <p className="py-12 text-center text-zinc-400">Loading owner dashboard…</p>;
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Owner Dashboard</h1>
          <p className="text-sm text-zinc-400">Business date: {data.business_date}</p>
        </div>
        <span className="rounded-full border border-amber-500/40 bg-amber-950/40 px-3 py-1 text-xs font-semibold text-amber-300">
          Payments: TEST MODE only (I6)
        </span>
      </div>

      <section className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-2xl border border-zinc-800 bg-zinc-900 p-5">
          <p className="text-xs font-semibold uppercase text-zinc-400">Orders Today</p>
          <p className="mt-2 text-3xl font-extrabold text-white">{data.orders_today}</p>
          <p className="mt-1 text-xs text-zinc-400">
            Gross (non-cancelled): {formatInr(data.gross_orders_paise_today)}
          </p>
        </div>
        <div className="rounded-2xl border border-zinc-800 bg-zinc-900 p-5">
          <p className="text-xs font-semibold uppercase text-zinc-400">Test-Mode Revenue (Paid)</p>
          <p className="mt-2 text-3xl font-extrabold text-emerald-400">
            {formatInr(data.test_revenue_paise_today)}
          </p>
          <p className="mt-1 text-xs text-zinc-400">{data.paid_orders_today} paid orders</p>
        </div>
        <div className="rounded-2xl border border-zinc-800 bg-zinc-900 p-5">
          <p className="text-xs font-semibold uppercase text-zinc-400">Voice Calls Today</p>
          <p className="mt-2 text-3xl font-extrabold text-white">{data.calls_today}</p>
        </div>
        <div className="rounded-2xl border border-zinc-800 bg-zinc-900 p-5">
          <p className="text-xs font-semibold uppercase text-zinc-400">Status Breakdown</p>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {Object.keys(data.by_status).length === 0 ? (
              <span className="text-sm text-zinc-500">No orders today</span>
            ) : (
              Object.entries(data.by_status).map(([status, count]) => (
                <span
                  key={status}
                  className="rounded-lg bg-zinc-800 px-2.5 py-1 text-xs font-semibold text-zinc-200"
                >
                  {status}: {count}
                </span>
              ))
            )}
          </div>
        </div>
      </section>

      <section className="rounded-2xl border border-zinc-800 bg-zinc-900 p-5">
        <h2 className="text-lg font-bold text-white">Voice Latency (Recent Calls)</h2>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-zinc-800 text-xs uppercase text-zinc-400">
                <th className="py-2 pr-4">Stage (from speech end)</th>
                <th className="py-2 pr-4">Samples</th>
                <th className="py-2 pr-4">p50</th>
                <th className="py-2">p95</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(data.latency_ms).map(([stage, stats]) => (
                <tr key={stage} className="border-b border-zinc-800/60 last:border-0">
                  <td className="py-2.5 pr-4 font-medium text-zinc-200">
                    {STAGE_LABELS[stage] ?? stage}
                  </td>
                  <td className="py-2.5 pr-4 text-zinc-400">{stats.n}</td>
                  <td className="py-2.5 pr-4 font-semibold text-white">{formatMs(stats.p50)}</td>
                  <td className="py-2.5 font-semibold text-white">{formatMs(stats.p95)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-bold text-white">Latest Eval Scores</h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
          <EvalCard title="ASR Baseline" suite={data.evals.asr} />
          <EvalCard title="Menu Search" suite={data.evals.menu_search} />
          <EvalCard title="Order Agent" suite={data.evals.agent} />
          <EvalCard title="Voice A vs B" suite={data.evals.voice} />
        </div>
      </section>
    </div>
  );
}
