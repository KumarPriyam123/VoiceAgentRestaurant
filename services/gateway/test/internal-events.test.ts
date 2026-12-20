import request from "supertest";
import { describe, expect, it } from "vitest";

import { CORE_TOKEN, makeTestGateway, sampleOrder } from "./fakes.js";

describe("POST /internal/events (idempotent outbox consumer)", () => {
  it("rejects missing or wrong INTERNAL_TOKEN_CORE with 401", async () => {
    const { app } = makeTestGateway();
    const res = await request(app).post("/internal/events").send({});
    expect(res.status).toBe(401);

    const bad = await request(app)
      .post("/internal/events")
      .set("authorization", "Bearer wrong-token")
      .send({});
    expect(bad.status).toBe(401);
  });

  it("creates one test-mode payment link and sends order_confirmation once across retries", async () => {
    const { app, core, whatsapp, razorpay } = makeTestGateway();
    const order = sampleOrder();
    core.setTarget(order.id, {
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

    const envelope = {
      event_id: 10,
      aggregate_type: "order",
      aggregate_id: order.id,
      event_type: "order.placed",
      payload: { order_id: order.id, number: order.number, total_paise: 52500 },
      created_at: "2026-12-21T10:00:00Z",
    };

    const first = await request(app)
      .post("/internal/events")
      .set("authorization", `Bearer ${CORE_TOKEN}`)
      .send(envelope);
    expect(first.status).toBe(200);
    expect(first.body).toMatchObject({ status: "sent", kind: "placed" });
    expect(razorpay.created).toHaveLength(1);
    expect(razorpay.created[0]?.amountPaise).toBe(52500);
    expect(razorpay.created[0]?.orderNumber).toBe("CC-261221-001");
    expect(whatsapp.templates).toHaveLength(1);
    expect(whatsapp.templates[0]?.name).toBe("order_confirmation");
    expect(whatsapp.templates[0]?.buttonUrlSuffix).toBe("testLink1");
    expect(whatsapp.texts).toHaveLength(0);

    // Relay retry of the same event: completely idempotent no-op.
    const retry = await request(app)
      .post("/internal/events")
      .set("authorization", `Bearer ${CORE_TOKEN}`)
      .send(envelope);
    expect(retry.status).toBe(200);
    expect(retry.body).toEqual({ status: "skipped", reason: "already_notified" });
    expect(razorpay.created).toHaveLength(1);
    expect(whatsapp.templates).toHaveLength(1);
  });

  it("sends payment_received template outside 24h window and deduplicates retries", async () => {
    const { app, core, whatsapp } = makeTestGateway();
    const order = sampleOrder({ payment_status: "paid" });
    core.setTarget(order.id, {
      order,
      consented: true,
      phone: "919876543210",
      last_inbound_at: null, // outside 24h window
      payment_link_id: "plink_test_1",
      payment_link_url: "https://rzp.io/i/testLink1",
      payment_link_expires_at: null,
      placed_notified_at: "2026-12-21T10:00:00Z",
      paid_notified_at: null,
    });

    const envelope = {
      event_id: 11,
      aggregate_type: "order",
      aggregate_id: order.id,
      event_type: "order.paid",
      payload: { order_id: order.id, number: order.number, total_paise: 52500 },
      created_at: "2026-12-21T10:02:00Z",
    };

    const first = await request(app)
      .post("/internal/events")
      .set("authorization", `Bearer ${CORE_TOKEN}`)
      .send(envelope);
    expect(first.status).toBe(200);
    expect(first.body).toMatchObject({ status: "sent", kind: "paid", mode: "template" });
    expect(whatsapp.texts).toHaveLength(0);
    expect(whatsapp.templates).toHaveLength(1);
    expect(whatsapp.templates[0]?.name).toBe("payment_received");

    const retry = await request(app)
      .post("/internal/events")
      .set("authorization", `Bearer ${CORE_TOKEN}`)
      .send(envelope);
    expect(retry.status).toBe(200);
    expect(retry.body).toEqual({ status: "skipped", reason: "already_notified" });
    expect(whatsapp.templates).toHaveLength(1);
  });
});
