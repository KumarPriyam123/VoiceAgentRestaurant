import request from "supertest";
import { describe, expect, it } from "vitest";

import { makeApp } from "./helpers.js";

describe("gateway app", () => {
  it("GET /healthz returns 200", async () => {
    const res = await request(makeApp().app).get("/healthz");
    expect(res.status).toBe(200);
    expect(res.body).toEqual({ status: "ok", service: "gateway" });
  });

  it("generates a request id", async () => {
    const res = await request(makeApp().app).get("/healthz");
    expect(res.headers["x-request-id"]).toMatch(/^[0-9a-f]{32}$/);
  });

  it("propagates a safe request id and replaces an unsafe one", async () => {
    const { app } = makeApp();
    const ok = await request(app).get("/healthz").set("X-Request-ID", "abc-123");
    expect(ok.headers["x-request-id"]).toBe("abc-123");
    const bad = await request(app).get("/healthz").set("X-Request-ID", "bad id <x>");
    expect(bad.headers["x-request-id"]).toMatch(/^[0-9a-f]{32}$/);
  });

  it("writes a JSON access log line with the request id", async () => {
    const { app, lines } = makeApp();
    await request(app).get("/healthz").set("X-Request-ID", "trace-me");
    const access = lines.find((l) => l.msg === "request");
    expect(access).toMatchObject({
      service: "gateway",
      level: "INFO",
      request_id: "trace-me",
      path: "/healthz",
      status: 200,
    });
    expect(typeof access?.ts).toBe("string");
  });

  it("unknown routes return JSON 404 without framework headers", async () => {
    const res = await request(makeApp().app).get("/nope");
    expect(res.status).toBe(404);
    expect(res.body).toEqual({ error: "not_found" });
    expect(res.headers["x-powered-by"]).toBeUndefined();
  });
});
