import { Writable } from "node:stream";

import { createApp } from "../src/app.js";
import { loadEnv } from "../src/env.js";
import { createLogger } from "../src/logger.js";

export const TEST_TOKEN = "g".repeat(48);

/** An app whose JSON log lines are captured in memory. */
export function makeApp(): { app: ReturnType<typeof createApp>; lines: Record<string, unknown>[] } {
  const lines: Record<string, unknown>[] = [];
  const sink = new Writable({
    write(chunk: Buffer, _enc, cb) {
      for (const line of chunk.toString().split("\n")) {
        if (line.trim()) lines.push(JSON.parse(line) as Record<string, unknown>);
      }
      cb();
    },
  });
  const env = loadEnv({ INTERNAL_TOKEN_GATEWAY: TEST_TOKEN });
  return { app: createApp(env, createLogger("INFO", sink)), lines };
}
