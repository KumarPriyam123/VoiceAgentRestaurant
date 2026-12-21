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
        filter_violations: z.number().nullable().optional(),
      }),
    )
    .optional(),
});

const genericSuiteSchema = z.object({
  suite: z.string(),
  created_at: z.string(),
  summary: z.record(z.string(), z.union([z.string(), z.number(), z.null()])).optional(),
});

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
              filter_violations: hybrid.filter_violations ?? null,
            }
          : {},
      };
    }
  }

  const readGeneric = (
    files: Array<{ name: string; content: unknown }>,
    suite: string,
    label: string,
  ): SuiteHeadline | null => {
    const latest = files.at(-1);
    if (!latest) return null;
    const parsed = genericSuiteSchema.safeParse(latest.content);
    if (!parsed.success) return null;
    return {
      suite,
      file: latest.name,
      created_at: parsed.data.created_at,
      audio_label: label,
      metrics: parsed.data.summary ?? {},
    };
  };

  return {
    asr,
    menu_search: menuSearch,
    agent: readGeneric(agentFiles, "agent", "scripted text conversations"),
    voice: readGeneric(voiceFiles, "voice", "live voice calls"),
  };
}
