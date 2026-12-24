import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

import { SignJWT } from "jose";
import request from "supertest";
import { describe, expect, it } from "vitest";

import {
  FakeVoiceClient,
  KITCHEN_EMAIL,
  OWNER_EMAIL,
  STAFF_JWT_SECRET,
  makeTestGateway,
  sampleStaffOrder,
} from "./fakes.js";

const NOW = new Date("2026-12-21T10:00:00Z");

async function mintJwt(opts: {
  email?: string;
  role?: "owner" | "kitchen";
  issuer?: string;
  audience?: string;
  secret?: string;
  expOffsetSec?: number;
}): Promise<string> {
  const nowSec = Math.floor(NOW.getTime() / 1000);
  const secret = new TextEncoder().encode(opts.secret ?? STAFF_JWT_SECRET);
  return new SignJWT({
    email: opts.email ?? OWNER_EMAIL,
    role: opts.role ?? "owner",
  })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(opts.email ?? OWNER_EMAIL)
    .setIssuer(opts.issuer ?? "orderbol-web")
    .setAudience(opts.audience ?? "orderbol-gateway")
    .setIssuedAt(nowSec)
    .setExpirationTime(nowSec + (opts.expOffsetSec ?? 300))
    .sign(secret);
}

const ORDER_ID = "11111111-1111-4111-8111-111111111111";
const ITEM_ID = "44444444-4444-4444-8444-444444444444";
const CALL_ID = "66666666-6666-4666-8666-666666666666";

const STAFF_ROUTES: Array<{
  method: "get" | "post" | "patch" | "delete";
  path: string;
  body?: Record<string, unknown>;
  ownerOnly: boolean;
}> = [
  { method: "get", path: "/staff/me", ownerOnly: false },
  { method: "get", path: "/staff/orders", ownerOnly: false },
  {
    method: "post",
    path: `/staff/orders/${ORDER_ID}/transitions`,
    body: { to: "accepted", expected_version: 1 },
    ownerOnly: false,
  },
  { method: "get", path: "/staff/menu", ownerOnly: false },
  {
    method: "patch",
    path: `/staff/menu/items/${ITEM_ID}/availability`,
    body: { available: false },
    ownerOnly: false,
  },
  { method: "get", path: "/staff/calls", ownerOnly: true },
  { method: "get", path: `/staff/calls/${CALL_ID}`, ownerOnly: true },
  {
    method: "patch",
    path: `/staff/calls/${CALL_ID}/flag`,
    body: { flagged: true, note: "check audio" },
    ownerOnly: true,
  },
  { method: "get", path: "/staff/dashboard", ownerOnly: true },
  { method: "get", path: "/staff/invites", ownerOnly: true },
  { method: "post", path: "/staff/invites", body: { label: "a friend" }, ownerOnly: true },
  { method: "delete", path: `/staff/invites/${CALL_ID}`, ownerOnly: true },
];

describe("staff JWT auth and RBAC", () => {
  it("rejects unauthenticated requests on every staff route (including SSE and audio)", async () => {
    const { app } = makeTestGateway();
    for (const route of STAFF_ROUTES) {
      const req = request(app)[route.method](route.path);
      const res = route.body ? await req.send(route.body) : await req;
      expect(res.status, `${route.method.toUpperCase()} ${route.path}`).toBe(401);
    }
    expect((await request(app).get("/staff/events")).status).toBe(401);
    expect((await request(app).get(`/staff/calls/${CALL_ID}/audio/guest`)).status).toBe(401);
  });

  it("rejects bad signature, wrong issuer, wrong audience, and expired JWT", async () => {
    const { app } = makeTestGateway();
    const badTokens = [
      await mintJwt({ secret: "w".repeat(48) }),
      await mintJwt({ issuer: "wrong-issuer" }),
      await mintJwt({ audience: "wrong-audience" }),
      await mintJwt({ expOffsetSec: -60 }),
    ];
    for (const token of badTokens) {
      const res = await request(app).get("/staff/orders").set("Authorization", `Bearer ${token}`);
      expect(res.status).toBe(401);
    }
  });

  it("rejects non-allowlisted users and role escalation on every route", async () => {
    const { app } = makeTestGateway();
    const outsider = await mintJwt({ email: "stranger@example.com", role: "owner" });
    const escalated = await mintJwt({ email: KITCHEN_EMAIL, role: "owner" });

    for (const route of STAFF_ROUTES) {
      for (const token of [outsider, escalated]) {
        const req = request(app)[route.method](route.path).set("Authorization", `Bearer ${token}`);
        const res = route.body ? await req.send(route.body) : await req;
        expect(res.status, `${route.method.toUpperCase()} ${route.path}`).toBe(403);
      }
    }
  });

  it("enforces owner-only routes against kitchen users", async () => {
    const { app } = makeTestGateway();
    const kitchenToken = await mintJwt({ email: KITCHEN_EMAIL, role: "kitchen" });
    for (const route of STAFF_ROUTES) {
      const req = request(app)[route.method](route.path).set(
        "Authorization",
        `Bearer ${kitchenToken}`,
      );
      const res = route.body ? await req.send(route.body) : await req;
      expect(res.status, `${route.method.toUpperCase()} ${route.path}`).toBe(
        route.ownerOnly ? 403 : 200,
      );
    }
  });

  it("lets the owner create, see and withdraw invite codes", async () => {
    const { app } = makeTestGateway();
    const auth = `Bearer ${await mintJwt({})}`;
    const send = (body: object) =>
      request(app).post("/staff/invites").set("Authorization", auth).send(body);
    const made = await send({ label: " a friend " });
    expect([made.status, made.headers["cache-control"]]).toEqual([201, "no-store"]);
    const { id, code } = made.body as { id: string; code: string };
    expect(code).toBe("AAAA-BBBB-CCCC");
    expect((await send({ label: "x", calls_per_day: 1000 })).status).toBe(400);
    await request(app).delete(`/staff/invites/${id}`).set("Authorization", auth);
    const list = await request(app).get("/staff/invites").set("Authorization", auth);
    expect(list.text).not.toContain(code);
    expect(list.body).toMatchObject({
      invites: [{ label: "a friend", calls_per_day: 5, revoked: true }],
      daily_spend_paise: 30000,
    });
  });

  it("passes through 409 VERSION_CONFLICT on stale transitions without overwriting", async () => {
    const { app, core } = makeTestGateway();
    core.staffOrders = [sampleStaffOrder({ version: 2, status: "accepted" })];
    const token = await mintJwt({ email: KITCHEN_EMAIL, role: "kitchen" });
    const res = await request(app)
      .post(`/staff/orders/${ORDER_ID}/transitions`)
      .set("Authorization", `Bearer ${token}`)
      .send({ to: "preparing", expected_version: 1 });
    expect(res.status).toBe(409);
    const body = res.body as { error: { code: string; details: { current_version: number } } };
    expect(body.error.code).toBe("VERSION_CONFLICT");
    expect(body.error.details.current_version).toBe(2);
    expect(core.staffOrders[0]?.status).toBe("accepted");
  });

  it("tells phone calls from calls in the browser", async () => {
    const { app } = makeTestGateway();
    const ownerToken = await mintJwt({ email: OWNER_EMAIL, role: "owner" });
    const listed = async (query: string) => {
      const res = await request(app)
        .get(`/staff/calls${query}`)
        .set("Authorization", `Bearer ${ownerToken}`);
      return (res.body as { calls: Array<{ line: string }> }).calls.map((c) => c.line);
    };
    expect(await listed("?line=browser")).toEqual(["browser"]);
    expect(await listed("?line=phone")).toEqual([]);
    expect(await listed("?line=fax")).toEqual(["browser"]); // not a filter we know: ignored
  });

  it("serves call audio strictly through valid short-lived scoped signed URLs", async () => {
    const voice = new FakeVoiceClient();
    const wav = new Uint8Array([82, 73, 70, 70, 1, 2, 3, 4]);
    voice.setRecording(CALL_ID, "guest", wav);
    const { app } = makeTestGateway({ deps: { voice } });

    const ownerToken = await mintJwt({ email: OWNER_EMAIL, role: "owner" });
    const detail = await request(app)
      .get(`/staff/calls/${CALL_ID}`)
      .set("Authorization", `Bearer ${ownerToken}`);
    expect(detail.status).toBe(200);
    const detailBody = detail.body as { audio_urls: { guest: string } };
    const guestUrl = new URL(detailBody.audio_urls.guest, "http://127.0.0.1");
    const signedToken = guestUrl.searchParams.get("token");
    if (!signedToken) throw new Error("missing signed audio token");

    // Valid signed URL works without Bearer header and supports Range requests.
    const ok = await request(app).get(`/staff/calls/${CALL_ID}/audio/guest?token=${signedToken}`);
    expect(ok.status).toBe(200);
    expect(ok.headers["cache-control"]).toBe("private, no-store");
    expect(Buffer.from(ok.body as Buffer)).toEqual(Buffer.from(wav));

    const range = await request(app)
      .get(`/staff/calls/${CALL_ID}/audio/guest?token=${signedToken}`)
      .set("Range", "bytes=0-3");
    expect(range.status).toBe(206);
    expect(range.headers["content-range"]).toBe("bytes 0-3/8");

    // Scope mismatch (assistant track or different call_id) is rejected with 403.
    const wrongTrack = await request(app).get(
      `/staff/calls/${CALL_ID}/audio/assistant?token=${signedToken}`,
    );
    expect(wrongTrack.status).toBe(403);
    const otherCall = "99999999-9999-4999-8999-999999999999";
    const wrongCall = await request(app).get(
      `/staff/calls/${otherCall}/audio/guest?token=${signedToken}`,
    );
    expect(wrongCall.status).toBe(403);

    // Expired audio token -> 401.
    const expired = await new SignJWT({
      call_id: CALL_ID,
      track: "guest",
      scope: "call_audio",
    })
      .setProtectedHeader({ alg: "HS256" })
      .setSubject(OWNER_EMAIL)
      .setIssuer("orderbol-web")
      .setAudience("orderbol-gateway:audio")
      .setIssuedAt(Math.floor(NOW.getTime() / 1000) - 600)
      .setExpirationTime(Math.floor(NOW.getTime() / 1000) - 300)
      .sign(new TextEncoder().encode(STAFF_JWT_SECRET));
    expect(
      (await request(app).get(`/staff/calls/${CALL_ID}/audio/guest?token=${expired}`)).status,
    ).toBe(401);
  });

  it("reads latest eval scores with explicit synthetic audio labelling for owner dashboard", async () => {
    const dir = await mkdtemp(path.join(os.tmpdir(), "orderbol-evals-"));
    try {
      await mkdir(path.join(dir, "asr"), { recursive: true });
      await mkdir(path.join(dir, "menu_search"), { recursive: true });
      await writeFile(
        path.join(dir, "asr", "20261208T164906Z.json"),
        JSON.stringify({
          suite: "asr",
          created_at: "2026-12-08T16:49:06+00:00",
          engines: [
            {
              id: "elevenlabs-scribe-v3-menu-hints",
              subsets: {
                synthetic: {
                  wer: 0.003,
                  dish_error_rate: 0.001,
                  latency_ms: { p50: 740, p95: 1066 },
                },
              },
            },
          ],
        }),
      );
      await writeFile(
        path.join(dir, "menu_search", "20261209T085205Z.json"),
        JSON.stringify({
          suite: "menu_search",
          created_at: "2026-12-09T08:52:05+00:00",
          dataset: { resolve_label: "synthetic-audio hypotheses" },
          search: [{ config: "hybrid:e5", recall_at_5: 0.961, mrr: 0.974, violations: 0 }],
        }),
      );

      const { app } = makeTestGateway({ deps: { evalsDir: dir } });
      const token = await mintJwt({ email: OWNER_EMAIL, role: "owner" });
      const res = await request(app)
        .get("/staff/dashboard")
        .set("Authorization", `Bearer ${token}`);
      expect(res.status).toBe(200);
      const dash = res.body as {
        test_revenue_paise_today: number;
        evals: {
          asr: { audio_label: string; metrics: { wer_pct: number } };
          menu_search: { metrics: { recall_at_5_pct: number } };
          agent: unknown;
          voice: unknown;
        };
      };
      expect(dash.test_revenue_paise_today).toBe(52500);
      expect(dash.evals.asr.audio_label).toBe("synthetic audio only (TTS)");
      expect(dash.evals.asr.metrics.wer_pct).toBe(0.3);
      expect(dash.evals.menu_search.metrics.recall_at_5_pct).toBe(96.1);
      expect(dash.evals.agent).toBeNull();
      expect(dash.evals.voice).toBeNull();
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });
});
