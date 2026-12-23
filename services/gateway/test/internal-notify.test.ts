import request from "supertest";
import { describe, expect, it } from "vitest";

import { signOrderbolWebhook } from "../src/signatures.js";
import { N8N_WEBHOOK_SECRET, makeTestGateway, sampleOrder } from "./fakes.js";

const ORDER_ID = "11111111-1111-4111-8111-111111111111";
const CART_ID = "77777777-7777-4777-8777-777777777777";

function postSigned(app: ReturnType<typeof makeTestGateway>["app"], bodyObj: Record<string, unknown>, sig?: string) {
  const raw = JSON.stringify(bodyObj);
  const header = sig ?? signOrderbolWebhook(Buffer.from(raw, "utf8"), N8N_WEBHOOK_SECRET);
  return request(app)
    .post("/internal/notify")
    .set("content-type", "application/json")
    .set("x-orderbol-signature", header)
    .send(raw);
}

describe("POST /internal/notify (HMAC-signed n8n notifications, I8)", () => {
  it("rejects missing, wrong-secret, or 1-byte tampered HMAC signatures with 401", async () => {
    const { app, whatsapp, telegram } = makeTestGateway();
    const payload = {
      event_id: "evt-bad-sig-1",
      kind: "error_alert",
      workflow_name: "daily-digest",
      execution_id: "exec-1",
      message: "timeout",
    };
    const raw = JSON.stringify(payload);
    const validSig = signOrderbolWebhook(Buffer.from(raw, "utf8"), N8N_WEBHOOK_SECRET);
    const wrongSig = signOrderbolWebhook(Buffer.from(raw, "utf8"), "x".repeat(48));

    expect(
      (await request(app).post("/internal/notify").set("content-type", "application/json").send(raw)).status,
    ).toBe(401);
    expect((await postSigned(app, payload, wrongSig)).status).toBe(401);
    // 1-byte body tamper with original signature -> 401
    expect(
      (
        await request(app)
          .post("/internal/notify")
          .set("content-type", "application/json")
          .set("x-orderbol-signature", validSig)
          .send(`${raw} `)
      ).status,
    ).toBe(401);

    expect(whatsapp.templates).toHaveLength(0);
    expect(telegram.messages).toHaveLength(0);
  });

  it("sends order-status template once and dedupes replays without logging raw phones", async () => {
    const { app, core, whatsapp, rawLines } = makeTestGateway();
    const order = sampleOrder({ id: ORDER_ID, status: "ready" });
    core.setTarget(ORDER_ID, {
      order,
      consented: true,
      phone: "919876543210",
      last_inbound_at: null,
      payment_link_id: null,
      payment_link_url: null,
      payment_link_expires_at: null,
      placed_notified_at: null,
      paid_notified_at: null,
    });

    const body = {
      event_id: `order-status:${ORDER_ID}:ready:3`,
      kind: "order_status",
      order_id: ORDER_ID,
      status: "ready",
    };
    const first = await postSigned(app, body);
    const replay = await postSigned(app, body);
    expect(first.status).toBe(200);
    expect((first.body as { status: string }).status).toBe("sent");
    expect(replay.status).toBe(200);
    expect((replay.body as { status: string }).status).toBe("duplicate");
    expect(whatsapp.templates).toHaveLength(1);
    expect(whatsapp.templates[0]?.name).toBe("order_status_update");
    expect(rawLines.join("\n")).not.toContain("9876543210");
  });

  it("sends at most one abandoned-cart nudge and refuses unconsented carts", async () => {
    const { app, core, whatsapp } = makeTestGateway();
    core.abandonedCarts.set(CART_ID, {
      consented: true,
      phone: "919876543210",
      itemCount: 2,
      totalPaise: 52500,
      nudged: false,
    });
    const unconsentedId = "88888888-8888-4888-8888-888888888888";
    core.abandonedCarts.set(unconsentedId, {
      consented: false,
      phone: "919876543211",
      itemCount: 1,
      totalPaise: 25000,
      nudged: false,
    });

    const denied = await postSigned(app, {
      event_id: `abandoned-cart:${unconsentedId}`,
      kind: "abandoned_cart_nudge",
      cart_id: unconsentedId,
    });
    expect(denied.status).toBe(200);
    expect((denied.body as { status: string; reason: string }).reason).toBe("no_consent");
    expect(whatsapp.templates).toHaveLength(0);

    const first = await postSigned(app, {
      event_id: `abandoned-cart:${CART_ID}`,
      kind: "abandoned_cart_nudge",
      cart_id: CART_ID,
    });
    const replay = await postSigned(app, {
      event_id: `abandoned-cart:${CART_ID}`,
      kind: "abandoned_cart_nudge",
      cart_id: CART_ID,
    });
    expect((first.body as { status: string }).status).toBe("sent");
    expect((replay.body as { status: string; reason: string }).reason).toBe("duplicate");
    expect(whatsapp.templates).toHaveLength(1);
    expect(whatsapp.templates[0]?.name).toBe("abandoned_cart_nudge");
  });

  it("sends daily-digest and error-alert once per event_id and supports dev dry-run", async () => {
    const { app, telegram } = makeTestGateway();
    const digest = {
      event_id: "daily-digest:2026-12-22",
      kind: "daily_digest",
      business_date: "2026-12-22",
      summary_text: "3 orders, ₹525 test revenue",
    };
    const r1 = await postSigned(app, digest);
    const r2 = await postSigned(app, digest);
    expect((r1.body as { status: string }).status).toBe("sent");
    expect((r2.body as { status: string }).status).toBe("duplicate");
    expect(telegram.messages).toHaveLength(1);

    const alert = {
      event_id: "error-alert:exec-42",
      kind: "error_alert",
      workflow_name: "order-status-notify",
      execution_id: "exec-42",
      node_name: "Notify Gateway",
      message: "HTTP 500",
    };
    expect(((await postSigned(app, alert)).body as { status: string }).status).toBe("sent");
    expect(((await postSigned(app, alert)).body as { status: string }).status).toBe("duplicate");
    expect(telegram.messages).toHaveLength(2);

    // Local dev dry-run when neither Telegram nor WhatsApp is configured.
    const dry = makeTestGateway({ deps: { whatsapp: null, telegram: null } });
    const dryRes = await postSigned(dry.app, alert);
    expect(dryRes.status).toBe(200);
    expect((dryRes.body as { status: string }).status).toBe("dry_run");
  });

  it("in prod, a missing provider answers 503 without using up the event or the cart's one nudge", async () => {
    const { app, core } = makeTestGateway({
      env: { APP_ENV: "prod" },
      deps: { whatsapp: null, telegram: null },
    });
    core.setTarget(ORDER_ID, {
      order: sampleOrder({ id: ORDER_ID, status: "ready" }),
      consented: true,
      phone: "919876543210",
      last_inbound_at: null,
      payment_link_id: null,
      payment_link_url: null,
      payment_link_expires_at: null,
      placed_notified_at: null,
      paid_notified_at: null,
    });
    core.abandonedCarts.set(CART_ID, {
      consented: true,
      phone: "919876543210",
      itemCount: 2,
      totalPaise: 52500,
      nudged: false,
    });
    const bodies = [
      {
        event_id: `order-status:${ORDER_ID}:ready:3`,
        kind: "order_status",
        order_id: ORDER_ID,
        status: "ready",
      },
      { event_id: `abandoned-cart:${CART_ID}`, kind: "abandoned_cart_nudge", cart_id: CART_ID },
      {
        event_id: "daily-digest:2026-12-22",
        kind: "daily_digest",
        business_date: "2026-12-22",
        summary_text: "3 orders",
      },
      {
        event_id: "error-alert:exec-7",
        kind: "error_alert",
        workflow_name: "daily-digest",
        execution_id: "exec-7",
        message: "HTTP 500",
      },
    ];
    for (const body of bodies) {
      expect((await postSigned(app, body)).status, body.kind).toBe(503);
    }
    // Nothing was consumed, so the retry after the configuration is fixed still sends.
    expect([...core.seenWebhooks]).toEqual([]);
    expect(core.abandonedCarts.get(CART_ID)?.nudged).toBe(false);
  });
});
