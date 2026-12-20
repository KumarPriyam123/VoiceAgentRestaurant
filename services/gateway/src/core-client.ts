// Gateway's internal HTTP client to services/core (I1: core is the only DB writer).
import { z } from "zod";

import { requestContext } from "./context.js";

const totalsSchema = z.object({
  subtotal_paise: z.number().int(),
  packaging_paise: z.number().int(),
  tax_paise: z.number().int(),
  tax_rate_bps: z.number().int(),
  total_paise: z.number().int(),
});

const orderSchema = z.object({
  id: z.string(),
  cart_id: z.string(),
  number: z.string(),
  status: z.string(),
  payment_status: z.string(),
  channel: z.enum(["dine_in", "takeaway"]),
  table_number: z.number().int().nullable(),
  note: z.string().nullable(),
  totals: totalsSchema,
  version: z.number().int(),
  created_at: z.string(),
});

const inboundWhatsappSchema = z.object({
  duplicate: z.boolean(),
  phone_hash: z.string().nullable(),
  masked_phone: z.string().nullable(),
  last_inbound_at: z.string().nullable(),
  latest_order: orderSchema.nullable(),
});

const whatsappTargetSchema = z.object({
  order: orderSchema,
  consented: z.boolean(),
  phone: z.string().nullable(),
  last_inbound_at: z.string().nullable(),
  payment_link_id: z.string().nullable(),
  payment_link_url: z.string().nullable(),
  payment_link_expires_at: z.string().nullable(),
  placed_notified_at: z.string().nullable(),
  paid_notified_at: z.string().nullable(),
});

const paymentLinkSchema = z.object({
  order_id: z.string(),
  payment_link_id: z.string(),
  payment_link_url: z.string(),
  expires_at: z.string().nullable(),
  created: z.boolean(),
});

const notificationSchema = z.object({
  order_id: z.string(),
  kind: z.enum(["placed", "paid"]),
  newly_marked: z.boolean(),
});

const paymentWebhookSchema = z.object({
  duplicate: z.boolean(),
  changed: z.boolean(),
  order: orderSchema.nullable(),
});

const staffRequestSchema = z.object({
  request_id: z.string(),
  status: z.literal("open"),
});

export type CoreOrder = z.infer<typeof orderSchema>;
export type InboundWhatsappResponse = z.infer<typeof inboundWhatsappSchema>;
export type WhatsappTarget = z.infer<typeof whatsappTargetSchema>;
export type SavedPaymentLink = z.infer<typeof paymentLinkSchema>;
export type MarkedNotification = z.infer<typeof notificationSchema>;
export type PaymentWebhookResponse = z.infer<typeof paymentWebhookSchema>;
export type StaffRequestResponse = z.infer<typeof staffRequestSchema>;

export interface CoreClient {
  inboundWhatsapp(input: {
    event_id: string;
    phone: string;
    received_at: string;
  }): Promise<InboundWhatsappResponse>;
  recordRazorpayPayment(input: {
    event_id: string;
    order_number: string;
    payment_link_id: string | null;
    payment_id: string | null;
    amount_paise: number | null;
    status: "paid" | "failed";
  }): Promise<PaymentWebhookResponse>;
  getWhatsappTarget(orderId: string): Promise<WhatsappTarget>;
  savePaymentLink(
    orderId: string,
    input: { payment_link_id: string; payment_link_url: string; expires_at: string | null },
  ): Promise<SavedPaymentLink>;
  markNotified(orderId: string, kind: "placed" | "paid"): Promise<MarkedNotification>;
  requestStaff(input: {
    reason: "guest_asked" | "other";
    channel: "dine_in" | "takeaway";
    table_number?: number | null;
    conversation_ref?: string;
  }): Promise<StaffRequestResponse>;
}

export class CoreApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code?: string,
  ) {
    super(message);
    this.name = "CoreApiError";
  }
}

export class HttpCoreClient implements CoreClient {
  private readonly baseUrl: string;

  constructor(
    baseUrl: string,
    private readonly token: string,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
  }

  inboundWhatsapp(input: {
    event_id: string;
    phone: string;
    received_at: string;
  }): Promise<InboundWhatsappResponse> {
    return this.request("POST", "/webhooks/whatsapp/inbound", inboundWhatsappSchema, input);
  }

  recordRazorpayPayment(input: {
    event_id: string;
    order_number: string;
    payment_link_id: string | null;
    payment_id: string | null;
    amount_paise: number | null;
    status: "paid" | "failed";
  }): Promise<PaymentWebhookResponse> {
    return this.request("POST", "/webhooks/razorpay/payment", paymentWebhookSchema, {
      source: "razorpay",
      ...input,
    });
  }

  getWhatsappTarget(orderId: string): Promise<WhatsappTarget> {
    return this.request(
      "GET",
      `/orders/${encodeURIComponent(orderId)}/whatsapp-target`,
      whatsappTargetSchema,
    );
  }

  savePaymentLink(
    orderId: string,
    input: { payment_link_id: string; payment_link_url: string; expires_at: string | null },
  ): Promise<SavedPaymentLink> {
    return this.request(
      "POST",
      `/orders/${encodeURIComponent(orderId)}/payment-link`,
      paymentLinkSchema,
      input,
    );
  }

  markNotified(orderId: string, kind: "placed" | "paid"): Promise<MarkedNotification> {
    return this.request(
      "POST",
      `/orders/${encodeURIComponent(orderId)}/notifications`,
      notificationSchema,
      { kind },
    );
  }

  requestStaff(input: {
    reason: "guest_asked" | "other";
    channel: "dine_in" | "takeaway";
    table_number?: number | null;
    conversation_ref?: string;
  }): Promise<StaffRequestResponse> {
    return this.request("POST", "/staff-requests", staffRequestSchema, input);
  }

  private async request<T>(
    method: "GET" | "POST",
    path: string,
    schema: z.ZodType<T>,
    body?: Record<string, unknown>,
  ): Promise<T> {
    const ctx = requestContext.getStore();
    const headers: Record<string, string> = {
      authorization: `Bearer ${this.token}`,
    };
    if (ctx?.request_id) headers["x-request-id"] = ctx.request_id;
    if (body !== undefined) headers["content-type"] = "application/json";

    const res = await this.fetchImpl(`${this.baseUrl}${path}`, {
      method,
      headers,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
    const text = await res.text();
    let json: unknown;
    try {
      json = JSON.parse(text);
    } catch {
      json = undefined;
    }
    if (!res.ok) {
      const errDetail =
        json && typeof json === "object" && "error" in json
          ? (json as { error?: { code?: string; message?: string } }).error
          : undefined;
      throw new CoreApiError(
        errDetail?.message ?? `core ${method} ${path} returned HTTP ${String(res.status)}`,
        res.status,
        errDetail?.code,
      );
    }
    return schema.parse(json);
  }
}
