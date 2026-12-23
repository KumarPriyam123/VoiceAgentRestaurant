import { describe, expect, it } from "vitest";

import {
  canSubmitWhatsappContact,
  normalizeWhatsappPhone,
  WHATSAPP_CONSENT_TEXT,
} from "../src/call/phone";
import { parseServerMessage } from "../src/call/protocol";
import { initialView, reduce } from "../src/call/state";

describe("web WhatsApp phone capture & consent", () => {
  it("normalizes Indian 10-digit and E.164 numbers and rejects invalid input", () => {
    expect(normalizeWhatsappPhone("9876543210")).toBe("919876543210");
    expect(normalizeWhatsappPhone("+91 98765-43210")).toBe("919876543210");
    expect(normalizeWhatsappPhone("09876543210")).toBe("919876543210");
    expect(normalizeWhatsappPhone("+1 555 123 4567")).toBe("15551234567");
    expect(normalizeWhatsappPhone("12345")).toBeNull();
    expect(normalizeWhatsappPhone("5555555555")).toBeNull();
  });

  it("requires explicit consent checkbox before submitting", () => {
    expect(canSubmitWhatsappContact("9876543210", false)).toBe(false);
    expect(canSubmitWhatsappContact("12345", true)).toBe(false);
    expect(canSubmitWhatsappContact("9876543210", true)).toBe(true);
  });

  it("records contact_saved in call state", () => {
    const msg = parseServerMessage(JSON.stringify({ type: "contact_saved", masked_phone: "**********10" }));
    expect(msg).not.toBeNull();
    const next = reduce(initialView, { type: "server", message: msg! });
    expect(next.contactMasked).toBe("**********10");
  });

  it("names every WhatsApp message the guest agrees to receive", () => {
    for (const message of ["order confirmation", "order updates", "payment link"]) {
      expect(WHATSAPP_CONSENT_TEXT).toContain(message);
    }
  });
});
