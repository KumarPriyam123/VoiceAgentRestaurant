import { describe, expect, it } from "vitest";

import { logLine } from "../src/log";
import { resolveRequestId } from "../src/request-id";

describe("web logging", () => {
  it("writes JSON with request id and masks phone numbers", () => {
    const line = JSON.parse(
      logLine("INFO", "guest 9876543210", { request_id: "r-1", phone: "+919876543210" }),
    ) as Record<string, unknown>;
    expect(line).toMatchObject({
      service: "web",
      level: "INFO",
      request_id: "r-1",
      msg: "guest ********10",
      phone: "**********10",
    });
  });

  it("keeps safe request ids and replaces unsafe ones", () => {
    expect(resolveRequestId("abc-123")).toBe("abc-123");
    expect(resolveRequestId("bad id <x>")).toMatch(/^[0-9a-f]{32}$/);
    expect(resolveRequestId(null)).toMatch(/^[0-9a-f]{32}$/);
  });
});
