import { describe, expect, it } from "vitest";

import {
  formatInr,
  isWithin24hWindow,
  WhatsappMessenger,
  WindowClosedError,
} from "../src/messenger.js";
import { FakeWhatsappClient, sampleOrder } from "./fakes.js";

const TEMPLATES = {
  orderConfirmation: "order_confirmation",
  paymentReceived: "payment_received",
  languageCode: "en",
};

describe("WhatsApp 24-hour window enforcement", () => {
  const now = new Date("2026-12-21T12:00:00Z");

  it("outside the 24-hour window only the template path is used and free-form is refused", async () => {
    const client = new FakeWhatsappClient();
    const messenger = new WhatsappMessenger(client, TEMPLATES, () => now);
    const staleInbound = "2026-12-20T11:59:59Z"; // 24h + 1s ago

    expect(isWithin24hWindow(null, now)).toBe(false);
    expect(isWithin24hWindow(staleInbound, now)).toBe(false);

    await expect(
      messenger.sendFreeform({
        to: "919876543210",
        lastInboundAt: staleInbound,
        body: "Hello",
      }),
    ).rejects.toThrow(WindowClosedError);
    await expect(
      messenger.sendFreeform({
        to: "919876543210",
        lastInboundAt: null,
        body: "Hello",
      }),
    ).rejects.toThrow(WindowClosedError);
    expect(client.texts).toHaveLength(0);

    // Order confirmation always uses the utility template with URL button suffix.
    await messenger.sendOrderConfirmation(
      { order: sampleOrder(), phone: "919876543210" },
      "https://rzp.io/i/abc999",
    );
    expect(client.texts).toHaveLength(0);
    expect(client.templates).toEqual([
      {
        to: "919876543210",
        name: "order_confirmation",
        languageCode: "en",
        bodyParams: ["CC-261221-001", "₹525", "Table 3"],
        buttonUrlSuffix: "abc999",
      },
    ]);

    // Payment confirmation outside 24h uses ONLY the utility template, never free-form text.
    const paid = await messenger.sendPaymentReceived({
      order: sampleOrder(),
      phone: "919876543210",
      last_inbound_at: staleInbound,
    });
    expect(paid.mode).toBe("template");
    expect(client.texts).toHaveLength(0);
    expect(client.templates).toHaveLength(2);
    expect(client.templates[1]).toEqual({
      to: "919876543210",
      name: "payment_received",
      languageCode: "en",
      bodyParams: ["CC-261221-001", "₹525"],
    });
  });

  it("inside the 24-hour window free-form replies are allowed", async () => {
    const client = new FakeWhatsappClient();
    const messenger = new WhatsappMessenger(client, TEMPLATES, () => now);
    const recentInbound = "2026-12-21T10:00:00Z"; // 2h ago

    expect(isWithin24hWindow(recentInbound, now)).toBe(true);

    const paid = await messenger.sendPaymentReceived({
      order: sampleOrder({ channel: "takeaway", table_number: null }),
      phone: "919876543210",
      last_inbound_at: recentInbound,
    });
    expect(paid.mode).toBe("text");
    expect(client.texts).toHaveLength(1);
    expect(client.texts[0]?.body).toContain("CC-261221-001");
    expect(client.texts[0]?.body).toContain("₹525");
  });

  it("formats Indian rupees accurately from integer paise", () => {
    expect(formatInr(52500)).toBe("₹525");
    expect(formatInr(12345650)).toBe("₹1,23,456.50");
  });
});
