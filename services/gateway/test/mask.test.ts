import { describe, expect, it } from "vitest";

import { maskPhones, maskValue } from "../src/mask.js";

describe("maskPhones", () => {
  it.each([
    ["call 9876543210 now", "call ********10 now"],
    ["+91 98765 43210", "**********10"],
    ["+919876543210", "**********10"],
  ])("masks %s", (raw, expected) => {
    expect(maskPhones(raw)).toBe(expected);
  });

  it.each(["order 1042 total 45000", "table 7", "2026-12-06T10:00:00Z"])(
    "leaves %s alone",
    (safe) => {
      expect(maskPhones(safe)).toBe(safe);
    },
  );

  it("masks nested values but never correlation ids", () => {
    expect(maskValue({ phone: "9876543210", request_id: "9876543210", nested: ["9876543210"] }))
      .toEqual({ phone: "********10", request_id: "9876543210", nested: ["********10"] });
  });
});
