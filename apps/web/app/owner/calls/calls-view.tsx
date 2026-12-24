"use client";

import { useCallback, useEffect, useState } from "react";

import { formatInr, formatMs } from "@/staff/kitchen-state";

interface CallSummary {
  id: string;
  pipeline: string;
  channel: string;
  table_number: number | null;
  started_at: string;
  ended_at: string | null;
  consent_played: boolean;
  outcome: string | null;
  recording_path: string | null;
  turns: number;
  latency_marks: Array<Record<string, unknown>>;
  cost_estimate_paise: number | null;
  script_id: string | null;
  line: string;
  flagged_for_review: boolean;
  review_note: string | null;
}

interface CallUsage {
  prices_as_of: string;
  usd_inr: number;
  lines: Array<{
    item: string;
    engine: string;
    quantity: number;
    unit: string;
    inr: number | null;
  }>;
}

interface CallDetail extends CallSummary {
  usage: CallUsage | null;
  summary: string | null;
  transcript: Array<{ seq: number; role: string; text: string }>;
  audio_urls: { guest: string; assistant: string; expires_at: string } | null;
}

export function CallsView() {
  const [calls, setCalls] = useState<CallSummary[]>([]);
  const [pipelineFilter, setPipelineFilter] = useState<"ALL" | "A" | "B">("ALL");
  const [flaggedOnly, setFlaggedOnly] = useState(false);
  const [phoneOnly, setPhoneOnly] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<CallDetail | null>(null);
  const [noteDraft, setNoteDraft] = useState("");
  const [savingFlag, setSavingFlag] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadCalls = useCallback(async () => {
    const qs = new URLSearchParams({ limit: "100" });
    if (pipelineFilter !== "ALL") qs.set("pipeline", pipelineFilter);
    if (flaggedOnly) qs.set("flagged", "true");
    if (phoneOnly) qs.set("line", "phone");
    const res = await fetch(`/api/staff/calls?${qs.toString()}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`Failed to load calls (HTTP ${res.status})`);
    const data = (await res.json()) as { calls: CallSummary[] };
    setCalls(data.calls);
  }, [pipelineFilter, flaggedOnly, phoneOnly]);

  const loadDetail = useCallback(async (callId: string) => {
    const res = await fetch(`/api/staff/calls/${encodeURIComponent(callId)}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`Failed to load call detail (HTTP ${res.status})`);
    const data = (await res.json()) as CallDetail;
    setDetail(data);
    setNoteDraft(data.review_note ?? "");
  }, []);

  useEffect(() => {
    let active = true;
    const qs = new URLSearchParams({ limit: "100" });
    if (pipelineFilter !== "ALL") qs.set("pipeline", pipelineFilter);
    if (flaggedOnly) qs.set("flagged", "true");
    if (phoneOnly) qs.set("line", "phone");
    fetch(`/api/staff/calls?${qs.toString()}`, { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Failed to load calls (HTTP ${res.status})`);
        const data = (await res.json()) as { calls: CallSummary[] };
        if (active) setCalls(data.calls);
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : "Could not load calls.");
      });
    return () => {
      active = false;
    };
  }, [pipelineFilter, flaggedOnly, phoneOnly]);

  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    fetch(`/api/staff/calls/${encodeURIComponent(selectedId)}`, { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Failed to load call detail (HTTP ${res.status})`);
        const data = (await res.json()) as CallDetail;
        if (!active) return;
        setDetail(data);
        setNoteDraft(data.review_note ?? "");
      })
      .catch((err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : "Could not load call.");
      });
    return () => {
      active = false;
    };
  }, [selectedId]);

  const updateFlag = async (flagged: boolean) => {
    if (!detail) return;
    setSavingFlag(true);
    setError(null);
    try {
      const res = await fetch(`/api/staff/calls/${encodeURIComponent(detail.id)}/flag`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ flagged, note: flagged ? noteDraft.trim() || null : null }),
      });
      if (!res.ok) throw new Error(`Could not update flag (HTTP ${res.status})`);
      await Promise.all([loadCalls(), loadDetail(detail.id)]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update flag.");
    } finally {
      setSavingFlag(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Call Log &amp; Transcripts</h1>
          <p className="text-sm text-zinc-400">
            Audio links are short-lived signed URLs (5 min expiry) and require recorded consent (I7).
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {(["ALL", "A", "B"] as const).map((p) => (
            <button
              key={p}
              type="button"
              onClick={() => setPipelineFilter(p)}
              className={`min-h-11 rounded-xl px-4 text-sm font-semibold ${
                pipelineFilter === p
                  ? "bg-amber-500 text-zinc-950"
                  : "border border-zinc-700 bg-zinc-900 text-zinc-300"
              }`}
            >
              {p === "ALL" ? "All Pipelines" : `Pipeline ${p}`}
            </button>
          ))}
          <button
            type="button"
            aria-pressed={phoneOnly}
            onClick={() => setPhoneOnly((v) => !v)}
            className={`min-h-11 rounded-xl border px-4 text-sm font-semibold ${
              phoneOnly
                ? "border-amber-500 bg-amber-500 text-zinc-950"
                : "border-zinc-700 bg-zinc-900 text-zinc-300"
            }`}
          >
            Phone only
          </button>
          <button
            type="button"
            onClick={() => setFlaggedOnly((v) => !v)}
            className={`min-h-11 rounded-xl border px-4 text-sm font-semibold ${
              flaggedOnly
                ? "border-rose-500 bg-rose-600 text-white"
                : "border-zinc-700 bg-zinc-900 text-zinc-300"
            }`}
          >
            Flagged only
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded-xl border border-rose-500/50 bg-rose-950/60 p-3 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="overflow-hidden rounded-2xl border border-zinc-800 bg-zinc-900 lg:col-span-5">
          {calls.length === 0 ? (
            <p className="p-8 text-center text-sm text-zinc-500">No calls found.</p>
          ) : (
            <ul className="divide-y divide-zinc-800">
              {calls.map((c) => (
                <li key={c.id}>
                  <button
                    type="button"
                    onClick={() => setSelectedId(c.id)}
                    className={`w-full px-4 py-3 text-left transition hover:bg-zinc-800/70 ${
                      selectedId === c.id ? "bg-zinc-800" : ""
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-bold text-white">
                        Pipeline {c.pipeline} ·{" "}
                        {c.channel === "dine_in" && c.table_number !== null
                          ? `Table ${c.table_number}`
                          : "Takeaway"}
                        {c.line === "phone" && " · Phone"}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {c.flagged_for_review && (
                          <span className="rounded-full bg-rose-500/20 px-2 py-0.5 text-[11px] font-bold text-rose-300">
                            Flagged
                          </span>
                        )}
                        <span className="rounded-full bg-zinc-700/70 px-2 py-0.5 text-[11px] font-semibold text-zinc-200">
                          {c.outcome ?? "open"}
                        </span>
                      </div>
                    </div>
                    <p className="mt-1 text-xs text-zinc-400">
                      {new Date(c.started_at).toLocaleString("en-IN")} · {c.turns} turns ·{" "}
                      {c.cost_estimate_paise !== null ? formatInr(c.cost_estimate_paise) : "cost —"}
                    </p>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="rounded-2xl border border-zinc-800 bg-zinc-900 p-5 lg:col-span-7">
          {!detail ? (
            <p className="py-12 text-center text-sm text-zinc-500">
              Select a call to inspect transcript, latency marks, audio, and review flag.
            </p>
          ) : (
            <div className="space-y-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="text-lg font-bold text-white">
                    Call {detail.id.slice(0, 8)}… · Pipeline {detail.pipeline}
                    {detail.line === "phone" && " · Phone"}
                  </h2>
                  <p className="text-xs text-zinc-400">
                    Id: <span className="font-mono">{detail.id}</span> ·{" "}
                    <a className="underline" href={`/privacy#call=${detail.id}`}>
                      Delete at the guest&apos;s request
                    </a>
                  </p>
                  <p className="text-xs text-zinc-400">
                    Outcome: {detail.outcome ?? "open"} · Consent:{" "}
                    {detail.consent_played ? "Played" : "Not played"} · Est. cost:{" "}
                    {detail.cost_estimate_paise !== null
                      ? formatInr(detail.cost_estimate_paise)
                      : "—"}
                  </p>
                </div>
                {detail.audio_urls && (
                  <button
                    type="button"
                    onClick={() => void loadDetail(detail.id)}
                    className="min-h-10 rounded-xl border border-zinc-700 px-3 text-xs font-semibold text-zinc-200 hover:bg-zinc-800"
                  >
                    Refresh audio links
                  </button>
                )}
              </div>

              {detail.summary && (
                <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-4">
                  <h3 className="text-sm font-bold text-white">Summary</h3>
                  <p className="mt-1 text-sm text-zinc-300">{detail.summary}</p>
                  <p className="mt-2 text-xs text-zinc-500">
                    Written by a language model from the transcript below.
                  </p>
                </div>
              )}

              {detail.audio_urls && (
                <div className="grid grid-cols-1 gap-3 rounded-xl border border-zinc-800 bg-zinc-950/60 p-4 sm:grid-cols-2">
                  <div>
                    <p className="mb-1 text-xs font-semibold text-zinc-400">Guest track</p>
                    <audio controls preload="none" src={detail.audio_urls.guest} className="w-full" />
                  </div>
                  <div>
                    <p className="mb-1 text-xs font-semibold text-zinc-400">Assistant track</p>
                    <audio controls preload="none" src={detail.audio_urls.assistant} className="w-full" />
                  </div>
                </div>
              )}

              {detail.usage && detail.usage.lines.length > 0 && (
                <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-4">
                  <h3 className="text-sm font-bold text-white">What this call used</h3>
                  <table className="mt-2 w-full text-xs text-zinc-300">
                    <tbody>
                      {detail.usage.lines.map((line, i) => (
                        <tr key={i} className="border-t border-zinc-800">
                          <td className="py-1.5 pr-3">
                            {line.item.replaceAll("_", " ")} ({line.engine})
                          </td>
                          <td className="py-1.5 pr-3 text-right tabular-nums">
                            {line.quantity.toLocaleString("en-IN")} {line.unit}
                          </td>
                          <td className="py-1.5 text-right tabular-nums">
                            {line.inr === null ? "no price" : `₹${line.inr.toFixed(4)}`}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="mt-2 text-xs text-zinc-500">
                    Estimate from list prices of {detail.usage.prices_as_of}, $1 = ₹
                    {detail.usage.usd_inr}. No GST.
                  </p>
                </div>
              )}

              <div className="rounded-xl border border-zinc-800 bg-zinc-950/60 p-4">
                <h3 className="text-sm font-bold text-white">Flag for Review</h3>
                <textarea
                  rows={2}
                  maxLength={500}
                  value={noteDraft}
                  onChange={(e) => setNoteDraft(e.target.value)}
                  placeholder="Optional note (e.g. dish misheard, barge-in cut read-back)…"
                  className="mt-2 w-full rounded-xl border border-zinc-700 bg-zinc-900 p-2.5 text-sm text-white placeholder:text-zinc-500"
                />
                <div className="mt-2 flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={savingFlag}
                    onClick={() => void updateFlag(true)}
                    className="min-h-11 rounded-xl bg-rose-600 px-4 text-sm font-bold text-white hover:bg-rose-500 disabled:opacity-50"
                  >
                    {detail.flagged_for_review ? "Update flag & note" : "Flag for review"}
                  </button>
                  {detail.flagged_for_review && (
                    <button
                      type="button"
                      disabled={savingFlag}
                      onClick={() => void updateFlag(false)}
                      className="min-h-11 rounded-xl border border-zinc-700 px-4 text-sm font-semibold text-zinc-200 hover:bg-zinc-800 disabled:opacity-50"
                    >
                      Clear flag
                    </button>
                  )}
                </div>
              </div>

              <div>
                <h3 className="mb-2 text-sm font-bold text-white">Transcript</h3>
                {detail.transcript.length === 0 ? (
                  <p className="text-sm text-zinc-500">No turns stored.</p>
                ) : (
                  <ol className="space-y-2">
                    {detail.transcript.map((turn) => (
                      <li
                        key={turn.seq}
                        className={`rounded-xl px-3 py-2 text-sm ${
                          turn.role === "guest"
                            ? "bg-zinc-800/80 text-zinc-100"
                            : turn.role === "assistant"
                              ? "bg-amber-950/30 text-amber-100"
                              : "bg-zinc-950 text-zinc-400"
                        }`}
                      >
                        <span className="mr-2 text-xs font-bold uppercase text-zinc-400">
                          {turn.role}
                        </span>
                        {turn.text}
                      </li>
                    ))}
                  </ol>
                )}
              </div>

              <div>
                <h3 className="mb-2 text-sm font-bold text-white">Latency Marks (ms from speech end)</h3>
                {detail.latency_marks.length === 0 ? (
                  <p className="text-sm text-zinc-500">No latency marks stored.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-zinc-800 text-zinc-400">
                          <th className="py-1.5 pr-3">Turn</th>
                          <th className="py-1.5 pr-3">STT</th>
                          <th className="py-1.5 pr-3">LLM 1st</th>
                          <th className="py-1.5 pr-3">TTS 1st</th>
                          <th className="py-1.5">Played</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detail.latency_marks.map((m, idx) => {
                          const end = typeof m.speech_end === "number" ? m.speech_end : null;
                          const delta = (key: string) =>
                            end !== null && typeof m[key] === "number"
                              ? formatMs((m[key] as number) - end)
                              : "—";
                          return (
                            <tr key={idx} className="border-b border-zinc-800/50 last:border-0">
                              <td className="py-1.5 pr-3">{String(m.turn ?? idx + 1)}</td>
                              <td className="py-1.5 pr-3">{delta("stt_final")}</td>
                              <td className="py-1.5 pr-3">{delta("llm_first_text")}</td>
                              <td className="py-1.5 pr-3">{delta("tts_first_audio")}</td>
                              <td className="py-1.5">{delta("first_audio_played")}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
