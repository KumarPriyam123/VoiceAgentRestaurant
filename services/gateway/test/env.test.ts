import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { EnvError, envSchema, loadEnv } from "../src/env.js";

const ENV_EXAMPLE = fileURLToPath(new URL("../../../.env.example", import.meta.url));

function exampleKeys(): Set<string> {
  const keys = new Set<string>();
  for (const raw of readFileSync(ENV_EXAMPLE, "utf8").split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const [key = ""] = line.split("=", 1);
    keys.add(key.trim());
  }
  return keys;
}

describe("gateway env", () => {
  it("requires the internal token", () => {
    expect(() => loadEnv({})).toThrow(EnvError);
  });

  it("rejects a short token without echoing its value", () => {
    try {
      loadEnv({ INTERNAL_TOKEN_GATEWAY: "secret-but-short" });
      expect.unreachable();
    } catch (err) {
      expect(err).toBeInstanceOf(EnvError);
      expect((err as Error).message).toContain("INTERNAL_TOKEN_GATEWAY");
      expect((err as Error).message).not.toContain("secret-but-short");
    }
  });

  it("every gateway env key is listed in .env.example", () => {
    const missing = Object.keys(envSchema.shape).filter((k) => !exampleKeys().has(k));
    expect(missing).toEqual([]);
  });

  it("refuses a Razorpay live key (I6) and accepts a test key", () => {
    const base = { INTERNAL_TOKEN_GATEWAY: "g".repeat(48) };
    expect(() => loadEnv({ ...base, RAZORPAY_KEY_ID: "rzp_live_1234567890" })).toThrow(EnvError);
    const ok = loadEnv({ ...base, RAZORPAY_KEY_ID: "rzp_test_1234567890" });
    expect(ok.RAZORPAY_KEY_ID).toBe("rzp_test_1234567890");
  });
});
