// The owner's dashboard against the result files the eval suites really write.
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { readLatestEvals } from "../src/evals-summary.js";

const COMMITTED = fileURLToPath(new URL("../../../evals/results", import.meta.url));

describe("readLatestEvals", () => {
  it("reads every figure of the committed results", async () => {
    const found = await readLatestEvals(COMMITTED);
    for (const suite of [found.asr, found.menu_search]) {
      expect(suite).not.toBeNull();
      expect(Object.keys(suite?.metrics ?? {}).length).toBeGreaterThan(3);
      expect(Object.values(suite?.metrics ?? {})).not.toContain(null);
    }
  });

  it("shows each compared model and pipeline", async () => {
    const dir = await mkdtemp(path.join(tmpdir(), "evals-"));
    try {
      await mkdir(path.join(dir, "agent"));
      await mkdir(path.join(dir, "voice"));
      await writeFile(
        path.join(dir, "agent", "1.json"),
        JSON.stringify({
          suite: "agent",
          created_at: "2027-01-02T10:00:00+00:00",
          summaries: [
            {
              provider: "openai",
              models: { large: "big", small: "little" },
              exact_cart_match: 0.925,
              readback_compliance: 1,
              unsafe_claims_spoken: 0,
              turn_ms: { p50: 900, p95: 2100 },
            },
          ],
        }),
      );
      const pipeline = (name: string, cost: number | null) => ({
        pipeline: name,
        calls: 10,
        cart_match: 9,
        latency_ms: { n: 40, p50: 1400, p95: 2600 },
        mean_cost_paise: cost,
      });
      await writeFile(
        path.join(dir, "voice", "1.json"),
        JSON.stringify({
          suite: "voice",
          created_at: "2027-01-03T10:00:00+00:00",
          summaries: [pipeline("A", 412.5), pipeline("B", null)],
        }),
      );
      const found = await readLatestEvals(dir);
      expect(found.agent?.metrics).toEqual({
        "big exact_cart_pct": 92.5,
        "big readback_pct": 100,
        "big unsafe_allergy_claims": 0,
        "big turn_p95_ms": 2100,
      });
      expect(found.voice?.metrics).toMatchObject({
        "A cart_match": "9/10",
        "A mean_cost_paise": 412.5,
        "B p95_ms": 2600,
        "B mean_cost_paise": null,
      });
      expect(found.asr).toBeNull();
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });
});
