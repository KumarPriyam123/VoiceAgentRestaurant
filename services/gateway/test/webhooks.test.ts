import { createHmac } from "node:crypto";

import request from "supertest";
import { describe, expect, it } from "vitest";

import {
  CORE_TOKEN,
  makeTestGateway,
  RZP_WEBHOOK_SECRET,
  sampleOrder,
  WA_APP_SECRET,
  WA_VERIFY_TOKEN,
} from "./fakes.js";

function signMeta(raw: string, secret = WA_APP_SECRET): string {
  return `sha256=${createHmac("sha256", secret).update(raw, "utf8").digest("hex")}`;
}

function signRazorpay(raw: string, secret = RZP_WEBHOOK_SECRET): string {
  return createHmac("sha256", secret).update(raw, "utf8").digest("hex");
}

function waMessagePayload(id: string, from: string, body: string): string {
  return JSON.stringify({
    object: "whatsapp_business_account",
    entry: [
      {
        id: "waba_1",
        changes: [
          {
            field: "messages",
            value: {
              messages: [
                {
                  id,
                  from,
                  timestamp: String(Math.floor(Date.parse("2026-12-21T10:00:00Z") / 1000)),
                  type: "text",
                  text: { body },
                },
              ],
            },
          },
        ],
      },
    ],
  });
}

function rzpPaidPayload(orderNumber: string, amountPaise: number): string {
  return JSON.stringify({
    entity: "event",
    event: "payment_link.paid",
    payload: {
      payment_link: {
        entity: {
          id: "plink_test_001",
          reference_id: orderNumber,
          amount: amountPaise,
          amount_paid: amountPaise,
          status: "paid",
        },
      },
      payment: {
        entity: {
          id: "pay_test_001",
          amount: amountPaise,
        },
      },
    },
  });
}

describe("WhatsApp and Razorpay webhooks (I8)", () => {
  it("GET /webhooks/whatsapp verifies hub.verify_token and echoes hub.challenge", async () => {
    const { app } = makeTestGateway();
    const ok = await request(app)
      .get("/webhooks/whatsapp")
      .query({ "hub.mode": "subscribe", "hub.verify_token": WA_VERIFY_TOKEN, "hub.challenge": "12345" });
    expect(ok.status).toBe(200);
    expect(ok.text).toBe("12345");

    const bad = await request(app)
      .get("/webhooks/whatsapp")
      .query({ "hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "12345" });
    expect(bad.status).toBe(403);
  });

  it("POST /webhooks/whatsapp returns 401 on missing or bad signature and changes nothing", async () => {
    const { app, core, whatsapp } = makeTestGateway();
    const raw = waMessagePayload("wamid.bad.1", "919876543210", "status");

    const missing = await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .send(raw);
    expect(missing.status).toBe(401);

    const wrong = await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(raw, "wrong-secret"))
      .send(raw);
    expect(wrong.status).toBe(401);

    // Even a 1-byte raw-body tamper after signing must fail.
    const tampered = await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(raw))
      .send(`${raw} `);
    expect(tampered.status).toBe(401);

    expect(core.inboundCalls).toHaveLength(0);
    expect(whatsapp.texts).toHaveLength(0);
  });

  it("handles inbound status and help once; replaying the same message id does nothing", async () => {
    const { app, core, whatsapp } = makeTestGateway();

    const statusRaw = waMessagePayload("wamid.status.1", "919876543210", "status");
    const r1 = await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(statusRaw))
      .send(statusRaw);
    expect(r1.status).toBe(200);
    expect(r1.body).toEqual({ status: "ok", processed: 1, duplicates: 0 });
    expect(whatsapp.texts).toHaveLength(1);
    expect(whatsapp.texts[0]?.body).toContain("CC-261221-001");
    expect(whatsapp.texts[0]?.body).toContain("₹525");

    // Replay the exact same WhatsApp webhook.
    const r1Replay = await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(statusRaw))
      .send(statusRaw);
    expect(r1Replay.status).toBe(200);
    expect(r1Replay.body).toEqual({ status: "ok", processed: 0, duplicates: 1 });
    expect(whatsapp.texts).toHaveLength(1);

    // Inbound "help" creates a staff handoff once.
    const helpRaw = waMessagePayload("wamid.help.1", "919876543210", "help");
    const r2 = await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(helpRaw))
      .send(helpRaw);
    expect(r2.status).toBe(200);
    expect(core.staffRequests).toHaveLength(1);
    expect(core.staffRequests[0]?.reason).toBe("guest_asked");
    expect(whatsapp.texts).toHaveLength(2);
  });

  it("POST /webhooks/razorpay returns 401 on bad signature and updates payment once on replay", async () => {
    const { app, core } = makeTestGateway();
    const raw = rzpPaidPayload("CC-261221-001", 52500);

    const bad = await request(app)
      .post("/webhooks/razorpay")
      .set("content-type", "application/json")
      .set("x-razorpay-signature", signRazorpay(raw, "wrong-secret"))
      .set("x-razorpay-event-id", "evt_rzp_1")
      .send(raw);
    expect(bad.status).toBe(401);
    expect(core.paymentCalls).toHaveLength(0);
    expect(core.latestOrder?.payment_status).toBe("pending");

    const first = await request(app)
      .post("/webhooks/razorpay")
      .set("content-type", "application/json")
      .set("x-razorpay-signature", signRazorpay(raw))
      .set("x-razorpay-event-id", "evt_rzp_1")
      .send(raw);
    expect(first.status).toBe(200);
    expect(first.body).toEqual({ status: "ok", duplicate: false, changed: true });
    expect(core.latestOrder?.payment_status).toBe("paid");
    expect(core.latestOrder?.version).toBe(2);

    // Replay the same webhook event: state does not change again.
    const replay = await request(app)
      .post("/webhooks/razorpay")
      .set("content-type", "application/json")
      .set("x-razorpay-signature", signRazorpay(raw))
      .set("x-razorpay-event-id", "evt_rzp_1")
      .send(raw);
    expect(replay.status).toBe(200);
    expect(replay.body).toEqual({ status: "ok", duplicate: true, changed: false });
    expect(core.latestOrder?.version).toBe(2);
  });

  it("never logs any unmasked phone number across WhatsApp, Razorpay and internal flows (I7)", async () => {
    const { app, core, rawLines } = makeTestGateway();
    const indianPhone = "919876543210";
    const intlPhone = "15551234567";

    const order = sampleOrder();
    core.setTarget(order.id, {
      order,
      consented: true,
      phone: indianPhone,
      last_inbound_at: null,
      payment_link_id: null,
      payment_link_url: null,
      payment_link_expires_at: null,
      placed_notified_at: null,
      paid_notified_at: null,
    });

    const wa1 = waMessagePayload("wamid.mask.1", indianPhone, "status");
    await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(wa1))
      .send(wa1);

    const wa2 = waMessagePayload("wamid.mask.2", intlPhone, "help");
    await request(app)
      .post("/webhooks/whatsapp")
      .set("content-type", "application/json")
      .set("x-hub-signature-256", signMeta(wa2))
      .send(wa2);

    await request(app)
      .post("/internal/events")
      .set("authorization", `Bearer ${CORE_TOKEN}`)
      .send({
        event_id: 1,
        aggregate_type: "order",
        aggregate_id: order.id,
        event_type: "order.placed",
        payload: { order_id: order.id, number: order.number, total_paise: 52500 },
        created_at: "2026-12-21T10:00:00Z",
      });

    expect(rawLines.length).toBeGreaterThan(0);
    const allLogs = rawLines.join("\n");
    expect(allLogs).not.toContain("9876543210");
    expect(allLogs).not.toContain("919876543210");
    expect(allLogs).not.toContain("15551234567");
  });
});
