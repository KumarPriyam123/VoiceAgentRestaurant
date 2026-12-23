// Read latest committed eval JSON summaries from evals/results/ for the owner dashboard (I11).
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

import { z } from "zod";

export interface SuiteHeadline {
  suite: string;
  file: string;
  created_at: string;
  audio_label: string;
  metrics: Record<string, string | number | null>;
}

export interface LatestEvalsSummary {
  asr: SuiteHeadline | null;
  menu_search: SuiteHeadline | null;
  agent: SuiteHeadline | null;
  voice: SuiteHeadline | null;
}

const asrSubsetSchema = z.object({
  wer: z.number().nullable().optional(),
  dish_error_rate: z.number().nullable().optional(),
  latency_ms: z
    .object({
      p50: z.number().nullable().optional(),
      p95: z.number().nullable().optional(),
    })
    .optional(),
});

const asrSchema = z.object({
  suite: z.literal("asr"),
  created_at: z.string(),
  engines: z
    .array(
      z.object({
        id: z.string(),
        subsets: z.record(z.string(), asrSubsetSchema),
      }),
    )
    .optional(),
});

const menuSearchSchema = z.object({
  suite: z.literal("menu_search"),
  created_at: z.string(),
  dataset: z
    .object({
      resolve_label: z.string().optional(),
      queries: z.number().optional(),
    })
    .optional(),
  search: z
    .array(
      z.object({
        config: z.string(),
        recall_at_5: z.number().nullable().optional(),
        mrr: z.number().nullable().optional(),
        violations: z.number().nullable().optional(),
      }),
    )
    .optional(),
});

const quantilesSchema = z.object({ p50: z.number().nullable(), p95: z.number().nullable() });

const agentSchema = z.object({
  suite: z.literal("agent"),
  created_at: z.string(),
  summaries: z
    .array(
      z.object({
        models: z.object({ large: z.string() }),
        exact_cart_match: z.number().nullable(),
        readback_compliance: z.number().nullable(),
        unsafe_claims_spoken: z.number(),
        turn_ms: quantilesSchema,
      }),
    )
    .min(1),
});

const voiceSchema = z.object({
  suite: z.literal("voice"),
  created_at: z.string(),
  summaries: z
    .array(
      z.object({
        pipeline: z.string(),
        calls: z.number(),
        cart_match: z.number(),
        latency_ms: quantilesSchema,
        mean_cost_paise: z.number().nullable(),
      }),
    )
    .min(1),
});

const pct = (rate: number | null): number | null =>
  rate === null ? null : Math.round(rate * 1000) / 10;

async function allJsonFiles(dir: string): Promise<Array<{ name: string; content: unknown }>> {
  let entries: string[];
  try {
    entries = await readdir(dir);
  } catch {
    return [];
  }
  const names = entries.filter((f) => f.endsWith(".json")).sort();
  const out: Array<{ name: string; content: unknown }> = [];
  for (const name of names) {
    try {
      const raw = await readFile(path.join(dir, name), "utf8");
      out.push({ name, content: JSON.parse(raw) as unknown });
    } catch {
      continue;
    }
  }
  return out;
}

export async function readLatestEvals(resultsRoot: string): Promise<LatestEvalsSummary> {
  const [asrFiles, searchFiles, agentFiles, voiceFiles] = await Promise.all([
    allJsonFiles(path.join(resultsRoot, "asr")),
    allJsonFiles(path.join(resultsRoot, "menu_search")),
    allJsonFiles(path.join(resultsRoot, "agent")),
    allJsonFiles(path.join(resultsRoot, "voice")),
  ]);

  // Keep real-audio and synthetic-audio results strictly separated (I11).
  // Prefer real audio if any committed file has it; otherwise report best synthetic.
  let bestReal: { file: string; created_at: string; engine: string; sub: z.infer<typeof asrSubsetSchema> } | null = null;
  let bestSynth: { file: string; created_at: string; engine: string; sub: z.infer<typeof asrSubsetSchema> } | null = null;
  for (const entry of asrFiles) {
    const parsed = asrSchema.safeParse(entry.content);
    if (!parsed.success || !parsed.data.engines) continue;
    for (const eng of parsed.data.engines) {
      const real = eng.subsets.real;
      if (real && typeof real.wer === "number") {
        if (!bestReal || real.wer < (bestReal.sub.wer ?? 1)) {
          bestReal = { file: entry.name, created_at: parsed.data.created_at, engine: eng.id, sub: real };
        }
      }
      const synth = eng.subsets.synthetic;
      if (synth && typeof synth.wer === "number") {
        if (!bestSynth || synth.wer < (bestSynth.sub.wer ?? 1)) {
          bestSynth = { file: entry.name, created_at: parsed.data.created_at, engine: eng.id, sub: synth };
        }
      }
    }
  }
  const chosenAsr = bestReal ?? bestSynth;
  const asr: SuiteHeadline | null = chosenAsr
    ? {
        suite: "asr",
        file: chosenAsr.file,
        created_at: chosenAsr.created_at,
        audio_label: bestReal ? "real audio" : "synthetic audio only (TTS)",
        metrics: {
          engine: chosenAsr.engine,
          wer_pct:
            typeof chosenAsr.sub.wer === "number" ? Math.round(chosenAsr.sub.wer * 1000) / 10 : null,
          dish_error_pct:
            typeof chosenAsr.sub.dish_error_rate === "number"
              ? Math.round(chosenAsr.sub.dish_error_rate * 1000) / 10
              : null,
          p50_ms: chosenAsr.sub.latency_ms?.p50 ?? null,
          p95_ms: chosenAsr.sub.latency_ms?.p95 ?? null,
        },
      }
    : null;

  let menuSearch: SuiteHeadline | null = null;
  const latestSearch = searchFiles.at(-1);
  if (latestSearch) {
    const parsed = menuSearchSchema.safeParse(latestSearch.content);
    if (parsed.success) {
      const hybrid =
        parsed.data.search?.find((s) => s.config.startsWith("hybrid")) ?? parsed.data.search?.[0];
      menuSearch = {
        suite: "menu_search",
        file: latestSearch.name,
        created_at: parsed.data.created_at,
        audio_label: parsed.data.dataset?.resolve_label ?? "text queries",
        metrics: hybrid
          ? {
              config: hybrid.config,
              recall_at_5_pct:
                typeof hybrid.recall_at_5 === "number"
                  ? Math.round(hybrid.recall_at_5 * 1000) / 10
                  : null,
              mrr: hybrid.mrr ?? null,
              filter_violations: hybrid.violations ?? null,
            }
          : {},
      };
    }
  }

  // One set of figures per compared model or pipeline, each named after it.
  let agent: SuiteHeadline | null = null;
  const latestAgent = agentFiles.at(-1);
  const agentRun = agentSchema.safeParse(latestAgent?.content);
  if (latestAgent && agentRun.success) {
    agent = {
      suite: "agent",
      file: latestAgent.name,
      created_at: agentRun.data.created_at,
      audio_label: "scripted text conversations",
      metrics: Object.fromEntries(
        agentRun.data.summaries.flatMap((m) => [
          [`${m.models.large} exact_cart_pct`, pct(m.exact_cart_match)],
          [`${m.models.large} readback_pct`, pct(m.readback_compliance)],
          [`${m.models.large} unsafe_allergy_claims`, m.unsafe_claims_spoken],
          [`${m.models.large} turn_p95_ms`, m.turn_ms.p95],
        ]),
      ),
    };
  }

  let voice: SuiteHeadline | null = null;
  const latestVoice = voiceFiles.at(-1);
  const voiceRun = voiceSchema.safeParse(latestVoice?.content);
  if (latestVoice && voiceRun.success) {
    voice = {
      suite: "voice",
      file: latestVoice.name,
      created_at: voiceRun.data.created_at,
      audio_label: "live calls spoken by a person",
      metrics: Object.fromEntries(
        voiceRun.data.summaries.flatMap((v): [string, number | string | null][] => [
          [`${v.pipeline} cart_match`, `${String(v.cart_match)}/${String(v.calls)}`],
          [`${v.pipeline} p50_ms`, v.latency_ms.p50],
          [`${v.pipeline} p95_ms`, v.latency_ms.p95],
          [`${v.pipeline} mean_cost_paise`, v.mean_cost_paise],
        ]),
      ),
    };
  }

  return { asr, menu_search: menuSearch, agent, voice };
}
