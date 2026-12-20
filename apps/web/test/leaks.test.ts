import { describe, expect, it } from "vitest";

import { canaries, findLeaks } from "../scripts/leaks";

describe("secrets in what the browser gets", () => {
  const planted = canaries("# comment\nOPENAI_API_KEY=\nLOG_LEVEL=INFO\nINTERNAL_TOKEN_VOICE=__X__\n");

  it("plants a value in every secret setting and no other", () => {
    expect(Object.keys(planted)).toEqual(["OPENAI_API_KEY", "INTERNAL_TOKEN_VOICE"]);
  });

  it("finds planted values and key shapes, and names them without the value", () => {
    expect(findLeaks("const a = 1;", planted)).toEqual([]);
    expect(findLeaks(`k="${planted.OPENAI_API_KEY}"`, planted)).toEqual(["OPENAI_API_KEY"]);
    const shaped = findLeaks('k="sk-proj-abcdefghijklmnop1234"', planted);
    expect(shaped).toHaveLength(1);
    expect(shaped.join()).not.toContain("abcdefghijklmnop");
  });
});
