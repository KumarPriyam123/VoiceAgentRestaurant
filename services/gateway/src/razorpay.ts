// Razorpay test-mode Payment Links client (I6: test mode only, never live keys).
// Official docs: https://razorpay.com/docs/api/payments/payment-links/create-standard/
import { z } from "zod";

export const RAZORPAY_BASE_URL = "https://api.razorpay.com/v1";

export type CreatePaymentLinkRequest = {
  amountPaise: number;
  orderNumber: string;
  description: string;
  expireByUnix: number;
};

export type CreatedPaymentLink = {
  id: string;
  shortUrl: string;
  status: string;
  amountPaise: number;
  expireByUnix: number;
  referenceId: string;
};

export interface RazorpayClient {
  createPaymentLink(req: CreatePaymentLinkRequest): Promise<CreatedPaymentLink>;
}

const createLinkResponseSchema = z.object({
  id: z.string().min(1),
  short_url: z.url(),
  status: z.string().min(1),
  amount: z.number().int().nonnegative(),
  expire_by: z.number().int().optional(),
  reference_id: z.string().optional(),
});

export class RazorpayApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
  ) {
    super(message);
    this.name = "RazorpayApiError";
  }
}

/** Extract the dynamic suffix for a WhatsApp template URL button (e.g. "i/AbCdEf" or "AbCdEf"). */
export function extractPaymentLinkSuffix(shortUrl: string): string {
  const url = new URL(shortUrl);
  const path = url.pathname.replace(/^\/+/, "");
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export class HttpRazorpayClient implements RazorpayClient {
  private readonly endpoint: string;
  private readonly authHeader: string;

  constructor(
    config: { keyId: string; keySecret: string; baseUrl?: string },
    private readonly fetchImpl: typeof fetch = fetch,
  ) {
    if (!config.keyId.startsWith("rzp_test_")) {
      throw new Error("Razorpay live keys are refused: test mode only (I6)");
    }
    const base = (config.baseUrl ?? RAZORPAY_BASE_URL).replace(/\/$/, "");
    this.endpoint = `${base}/payment_links`;
    const basic = Buffer.from(`${config.keyId}:${config.keySecret}`, "utf8").toString("base64");
    this.authHeader = `Basic ${basic}`;
  }

  async createPaymentLink(req: CreatePaymentLinkRequest): Promise<CreatedPaymentLink> {
    if (!Number.isInteger(req.amountPaise) || req.amountPaise <= 0) {
      throw new Error("payment link amount must be a positive integer in paise (I2)");
    }
    const body = {
      amount: req.amountPaise,
      currency: "INR",
      accept_partial: false,
      expire_by: req.expireByUnix,
      reference_id: req.orderNumber,
      description: req.description,
      // OrderBol delivers the link over WhatsApp; disable Razorpay's own SMS/email.
      notify: { sms: false, email: false },
      reminder_enable: false,
      notes: { order_number: req.orderNumber, mode: "test" },
    };
    const res = await this.fetchImpl(this.endpoint, {
      method: "POST",
      headers: {
        authorization: this.authHeader,
        "content-type": "application/json",
      },
      body: JSON.stringify(body),
    });
    const text = await res.text();
    let json: unknown;
    try {
      json = JSON.parse(text);
    } catch {
      json = undefined;
    }
    if (!res.ok) {
      const desc =
        json && typeof json === "object" && "error" in json
          ? (json as { error?: { description?: string } }).error?.description
          : undefined;
      throw new RazorpayApiError(
        desc ?? `Razorpay API HTTP ${String(res.status)}`,
        res.status,
      );
    }
    const parsed = createLinkResponseSchema.safeParse(json);
    if (!parsed.success) {
      throw new RazorpayApiError("unexpected Razorpay payment link response", res.status);
    }
    return {
      id: parsed.data.id,
      shortUrl: parsed.data.short_url,
      status: parsed.data.status,
      amountPaise: parsed.data.amount,
      expireByUnix: parsed.data.expire_by ?? req.expireByUnix,
      referenceId: parsed.data.reference_id ?? req.orderNumber,
    };
  }
}
