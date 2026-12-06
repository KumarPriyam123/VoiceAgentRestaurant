import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { envSchema, loadEnv } from "../src/env";

const ENV_EXAMPLE = fileURLToPath(new URL("../../../.env.example", import.meta.url));

describe("web env", () => {
  it("defaults are valid", () => {
    expect(loadEnv({}).GATEWAY_URL).toBe("http://127.0.0.1:4000");
  });

  it("rejects a bad URL without echoing the value", () => {
    expect(() => loadEnv({ GATEWAY_URL: "not a url secret-ish" })).toThrow(/GATEWAY_URL/);
    expect(() => loadEnv({ GATEWAY_URL: "not a url secret-ish" })).not.toThrow(/secret-ish/);
  });

  it("every web env key is listed in .env.example", () => {
    const keys = new Set(
      readFileSync(ENV_EXAMPLE, "utf8")
        .split("\n")
        .map((l) => l.trim())
        .filter((l) => l && !l.startsWith("#"))
        .map((l) => l.split("=", 1)[0]),
    );
    expect(Object.keys(envSchema.shape).filter((k) => !keys.has(k))).toEqual([]);
  });
});
