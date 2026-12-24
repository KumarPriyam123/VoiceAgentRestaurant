// The routes a guest's browser calls without signing in (P14). Failure mode guarded
// against: a stranger who gets around the limits and uses up the paid engines.
import { randomUUID } from "node:crypto";

import { createClient } from "redis";
import request from "supertest";
import { describe, expect, it } from "vitest";

import { TurnstileCheck, type BotCheck } from "../src/bot-check.js";
import { CoreApiError } from "../src/core-client.js";
import { EnvError } from "../src/env.js";
import { createLogger } from "../src/logger.js";
import {
  InMemoryRateLimiter,
  RedisRateLimiter,
  guestOf,
  type RateLimiter,
} from "../src/rate-limit.js";
import { FakeVoiceClient, makeTestGateway } from "./fakes.js";

const SITE = "http://localhost:3000";
const DEMO = { DEMO_MODE: "true", TURNSTILE_SECRET_KEY: "test-secret" };
const people: BotCheck = { passed: (token) => Promise.resolve(token === "person") };
const PASS = { code: "GOOD-CODE", bot_token: "person" };

function demo(deps: { limiter?: RateLimiter; botCheck?: BotCheck; hops?: string } = {}) {
  const { limiter, botCheck = people, hops = "0" } = deps;
  return makeTestGateway({
    env: { ...DEMO, TRUST_PROXY_HOPS: hops },
    deps: { botCheck, ...(limiter ? { limiter } : {}) },
  });
}

const code = (res: request.Response): string =>
  (res.body as { error: { code: string } }).error.code;

describe("a pass for the public demo", () => {
  it("is given to a person with a good code", async () => {
    const { app, core } = demo();
    const res = await request(app).post("/guest/passes").set("Origin", SITE).send(PASS);
    expect(res.status).toBe(201);
    expect(res.body).toEqual({ token: "pass-1", expires_in_s: 120 });
    expect(res.headers["access-control-allow-origin"]).toBe(SITE);
    expect(res.headers["cache-control"]).toBe("no-store");
    expect(core.passCodes).toEqual(["GOOD-CODE"]);
  });

  it("is refused to a bot before the code is even looked at", async () => {
    const { app, core } = demo();
    const res = await request(app)
      .post("/guest/passes")
      .send({ ...PASS, bot_token: "robot" });
    expect([res.status, code(res)]).toEqual([403, "BOT_CHECK_FAILED"]);
    for (const body of [{}, { code: "GOOD-CODE" }, { ...PASS, code: ["GOOD-CODE"] }, "text"]) {
      expect((await request(app).post("/guest/passes").send(body)).status).toBe(400);
    }
    expect(core.passCodes).toEqual([]);
  });

  it("answers a body it cannot read as the caller's mistake, not as an error of ours", async () => {
    const { app } = demo();
    const post = (body: string) =>
      request(app).post("/guest/passes").set("content-type", "application/json").send(body);
    expect((await post('{"code": ')).status).toBe(400);
    const huge = await post(JSON.stringify({ code: "x".repeat(5000) }));
    expect([huge.status, huge.body]).toEqual([413, { error: "invalid_request" }]);
  });

  it("says why core refused it, and nothing more about an unexpected failure", async () => {
    const { app, core } = demo();
    const refusals: [number, string][] = [
      [403, "INVITE_INVALID"],
      [429, "INVITE_USED_UP"],
      [503, "DEMO_PAUSED"],
    ];
    for (const [status, name] of refusals) {
      core.passError = new CoreApiError("no", status, name);
      const res = await request(app).post("/guest/passes").send(PASS);
      expect([res.status, code(res)]).toEqual([status, name]);
    }
    core.passError = new CoreApiError("password=hunter2", 500, "BOOM");
    const res = await request(app).post("/guest/passes").send(PASS);
    expect(res.status).toBe(500);
    expect(res.text).not.toContain("hunter2");
  });

  it("does not exist while the demo is not public", async () => {
    const { app } = makeTestGateway();
    expect((await request(app).post("/guest/passes").send(PASS)).status).toBe(404);
  });

  it("cannot be switched on without a bot check", () => {
    expect(() => makeTestGateway({ env: { DEMO_MODE: "true" } })).toThrow(EnvError);
  });
});

describe("limits per address", () => {
  it("stops an address after ten attempts, whatever it claims to be", async () => {
    const { app } = demo();
    for (let i = 0; i < 10; i += 1) {
      const res = await request(app)
        .post("/guest/passes")
        .set("X-Forwarded-For", `203.0.113.${String(i)}`)
        .send(PASS);
      expect(res.status).toBe(201);
    }
    const res = await request(app).post("/guest/passes").set("X-Forwarded-For", "203.0.113.99").send(PASS);
    expect([res.status, code(res), res.headers["retry-after"]]).toEqual([
      429,
      "TOO_MANY_ATTEMPTS",
      "600",
    ]);
  });

  it("tells guests apart behind one load balancer, by the address it added", async () => {
    const { app } = demo({ hops: "1" });
    const from = (forwarded: string) =>
      request(app).post("/guest/passes").set("X-Forwarded-For", forwarded).send(PASS);
    for (let i = 0; i < 10; i += 1) {
      // the left part is what the guest sent and may be anything
      expect((await from(`10.0.0.${String(i)}, 198.51.100.7`)).status).toBe(201);
    }
    expect((await from("10.9.9.9, 198.51.100.7")).status).toBe(429);
    expect((await from("198.51.100.8")).status).toBe(201);
  });

  it("refuses when attempts cannot be counted or people cannot be told from bots", async () => {
    const down = () => Promise.reject(new Error("down"));
    const limiter: RateLimiter = { allow: down, close: () => Promise.resolve() };
    for (const deps of [{ limiter }, { botCheck: { passed: down } }]) {
      const { app, core } = demo(deps);
      const res = await request(app).post("/guest/passes").send(PASS);
      expect([res.status, code(res)]).toEqual([503, "UNAVAILABLE"]);
      expect(core.passCodes).toEqual([]);
    }
  });

  it("starts again when the window is over", async () => {
    let now = new Date("2026-12-24T10:00:00Z");
    const limiter = new InMemoryRateLimiter(() => now);
    expect(await limiter.allow("a", 1, 60)).toBe(true);
    expect(await limiter.allow("a", 1, 60)).toBe(false);
    expect(await limiter.allow("b", 1, 60)).toBe(true);
    now = new Date(now.getTime() + 60_000);
    expect(await limiter.allow("a", 1, 60)).toBe(true);
  });

  it("counts an IPv6 network as one guest", () => {
    expect(guestOf("::ffff:203.0.113.5")).toBe("203.0.113.5");
    expect(guestOf("203.0.113.5")).toBe("203.0.113.5");
    expect(guestOf("2001:db8:0:1::5")).toBe("2001:db8:0:1::/64");
    expect(guestOf("2001:0DB8:0000:0001:aaaa:bbbb:cccc:dddd")).toBe("2001:db8:0:1::/64");
    expect(guestOf("2001:db8::1")).toBe("2001:db8:0:0::/64");
    expect(guestOf("::1")).toBe("0:0:0:0::/64");
    expect(guestOf(undefined)).toBe("unknown");
  });

  it("counts together in the real Redis, and the count ends", async () => {
    const url = process.env.REDIS_URL ?? "redis://127.0.0.1:46379/0";
    const probe = createClient({ url, socket: { reconnectStrategy: false } });
    probe.on("error", () => undefined);
    try {
      await probe.connect();
    } catch {
      if (process.env.REQUIRE_PG === "1") throw new Error("Redis unreachable with REQUIRE_PG=1");
      return;
    }
    const one = new RedisRateLimiter(url, createLogger("ERROR"));
    const two = new RedisRateLimiter(url, createLogger("ERROR"));
    const key = `test:${randomUUID()}`;
    try {
      await expect(one.allow(key, 5, 60)).rejects.toThrow(); // not connected: no waiting
      await Promise.all([one.start(), two.start()]);
      const answers = await Promise.all(
        Array.from({ length: 20 }, (_, i) => (i % 2 ? one : two).allow(key, 5, 60)),
      );
      expect(answers.filter(Boolean)).toHaveLength(5);
      const ttl = await probe.ttl(`ratelimit:${key}`);
      expect(ttl).toBeGreaterThan(0);
      expect(ttl).toBeLessThanOrEqual(60);
    } finally {
      await probe.del(`ratelimit:${key}`);
      await Promise.all([one.close(), two.close(), probe.close()]);
    }
  });
});

describe("other sites", () => {
  it("get no permission to read the answers", async () => {
    const { app } = demo();
    const ask = (origin: string) =>
      request(app)
        .options("/guest/passes")
        .set("Origin", origin)
        .set("Access-Control-Request-Method", "POST");
    const ours = await ask(SITE);
    expect([ours.status, ours.headers["access-control-allow-origin"]]).toEqual([204, SITE]);
    for (const origin of ["https://evil.example", "http://localhost:3000.evil.example", "null"]) {
      const res = await ask(origin);
      expect(res.headers["access-control-allow-origin"]).toBeUndefined();
      expect(res.headers["access-control-allow-credentials"]).toBeUndefined();
    }
  });
});

describe("deleting a call", () => {
  it("works with the call's id alone, demo or not", async () => {
    const voice = new FakeVoiceClient();
    const { app } = makeTestGateway({ deps: { voice } });
    const [mine, active] = [randomUUID(), randomUUID()];
    voice.calls = new Map([
      [mine, "ended"],
      [active, "active"],
    ]);
    const remove = (id: string) => request(app).delete(`/guest/calls/${id}`);
    expect((await remove(mine)).status).toBe(204);
    expect(code(await remove(mine))).toBe("CALL_NOT_FOUND");
    expect(code(await remove(active))).toBe("CALL_NOT_ENDED");
    expect(code(await remove("..%2Fretention"))).toBe("INVALID_CALL_ID");
    voice.down = true;
    const res = await remove(active);
    expect([res.status, code(res)]).toEqual([503, "UNAVAILABLE"]);
  });

  it("cannot be used to try many ids", async () => {
    const { app } = makeTestGateway({ deps: { voice: new FakeVoiceClient() } });
    const statuses = [];
    for (let i = 0; i < 11; i += 1) {
      statuses.push((await request(app).delete(`/guest/calls/${randomUUID()}`)).status);
    }
    expect(statuses).toEqual([...Array<number>(10).fill(404), 429]);
  });
});

describe("Turnstile", () => {
  it("sends the secret and the token, and nothing about the guest", async () => {
    const sent: unknown[] = [];
    const answer = (body: unknown): typeof fetch => (input, init) => {
      sent.push(input, Object.fromEntries(init?.body as URLSearchParams));
      return Promise.resolve(Response.json(body));
    };
    const good = new TurnstileCheck("s3cret", answer({ success: true, hostname: "x" }));
    expect(await good.passed("tok en")).toBe(true);
    expect(sent).toEqual([
      "https://challenges.cloudflare.com/turnstile/v0/siteverify",
      { secret: "s3cret", response: "tok en" },
    ]);
    const bad = answer({ success: false, "error-codes": ["timeout-or-duplicate"] });
    expect(await new TurnstileCheck("s", bad).passed("old")).toBe(false);
    await expect(new TurnstileCheck("s", answer("oops")).passed("t")).rejects.toThrow();
  });
});
