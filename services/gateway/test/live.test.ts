// Opt-in live smoke tests (LIVE=1). Never runs in CI or default test.sh.
import { describe, expect, it } from "vitest";

import { HttpRazorpayClient } from "../src/razorpay.js";

const isLive = process.env.LIVE === "1";

describe.skipIf(!isLive)("live smoke tests (P09)", () => {
  it("creates a Razorpay test-mode payment link when test keys are configured", async () => {
    const keyId = process.env.RAZORPAY_KEY_ID ?? "";
    const keySecret = process.env.RAZORPAY_KEY_SECRET ?? "";
    if (!keyId || !keySecret) return;
    const client = new HttpRazorpayClient({ keyId, keySecret });
    const expireByUnix = Math.floor(Date.now() / 1000) + 1800;
    const link = await client.createPaymentLink({
      amountPaise: 10000,
      orderNumber: `CC-SMOKE-${String(Date.now()).slice(-6)}`,
      description: "OrderBol live smoke test (test mode)",
      expireByUnix,
    });
    expect(link.shortUrl).toMatch(/^https:\/\//);
  });
});
