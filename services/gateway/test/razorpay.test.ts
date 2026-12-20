import { describe, expect, it } from "vitest";

import { extractPaymentLinkSuffix, HttpRazorpayClient } from "../src/razorpay.js";

describe("Razorpay test-mode payment links client", () => {
  it("refuses live keys (I6)", () => {
    expect(
      () => new HttpRazorpayClient({ keyId: "rzp_live_123456", keySecret: "secret" }),
    ).toThrow(/test mode only/i);
  });

  it("creates a standard payment link with integer paise, reference_id and expiry", async () => {
    let seenUrl = "";
    let seenAuth = "";
    let seenBody: Record<string, unknown> = {};

    const fakeFetch: typeof fetch = (input, init) => {
      seenUrl = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      seenAuth = new Headers(init?.headers).get("authorization") ?? "";
      seenBody = JSON.parse(typeof init?.body === "string" ? init.body : "{}") as Record<
        string,
        unknown
      >;
      return Promise.resolve(
        new Response(
          JSON.stringify({
            id: "plink_test_abc",
            short_url: "https://rzp.io/i/xyz789",
            status: "created",
            amount: 52500,
            expire_by: 1800000000,
            reference_id: "CC-261221-001",
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        ),
      );
    };

    const client = new HttpRazorpayClient(
      { keyId: "rzp_test_key123", keySecret: "secret456" },
      fakeFetch,
    );
    const link = await client.createPaymentLink({
      amountPaise: 52500,
      orderNumber: "CC-261221-001",
      description: "Chulha & Co. order CC-261221-001",
      expireByUnix: 1800000000,
    });

    expect(seenUrl).toBe("https://api.razorpay.com/v1/payment_links");
    expect(seenAuth).toBe(`Basic ${Buffer.from("rzp_test_key123:secret456").toString("base64")}`);
    expect(seenBody).toMatchObject({
      amount: 52500,
      currency: "INR",
      accept_partial: false,
      expire_by: 1800000000,
      reference_id: "CC-261221-001",
      notify: { sms: false, email: false },
    });
    expect(link.shortUrl).toBe("https://rzp.io/i/xyz789");
    expect(extractPaymentLinkSuffix(link.shortUrl)).toBe("xyz789");
  });
});
