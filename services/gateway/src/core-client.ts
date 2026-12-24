// Gateway's internal HTTP client to services/core (I1: core is the only DB writer).
import { z } from "zod";

import { outboundHeaders } from "./tracing.js";

const totalsSchema = z.object({
  subtotal_paise: z.number().int(),
  packaging_paise: z.number().int(),
  tax_paise: z.number().int(),
  tax_rate_bps: z.number().int(),
  total_paise: z.number().int(),
});

const orderLineSchema = z.object({
  item_id: z.string(),
  name_en: z.string(),
  name_hi: z.string(),
  qty: z.number().int(),
  unit_price_paise: z.number().int(),
  options: z.array(
    z.object({
      option_id: z.string(),
      group_key: z.string(),
      slug: z.string(),
      name_en: z.string(),
      name_hi: z.string(),
      price_delta_paise: z.number().int(),
    }),
  ),
  line_total_paise: z.number().int(),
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
  lines: z.array(orderLineSchema).optional(),
  totals: totalsSchema,
  version: z.number().int(),
  created_at: z.string(),
});

const staffOrderSchema = orderSchema.extend({
  updated_at: z.string(),
  lines: z.array(orderLineSchema),
});

const orderListSchema = z.object({
  orders: z.array(staffOrderSchema),
  server_time: z.string(),
});

const outboxEventListSchema = z.object({
  events: z.array(
    z.object({
      event_id: z.number().int().positive(),
      aggregate_type: z.string(),
      aggregate_id: z.string(),
      event_type: z.string(),
      payload: z.record(z.string(), z.unknown()),
      created_at: z.string(),
    }),
  ),
  latest_event_id: z.number().int().nonnegative(),
});

const menuOptionSchema = z.object({
  id: z.string(),
  slug: z.string(),
  name_en: z.string(),
  name_hi: z.string(),
  price_delta_paise: z.number().int(),
  is_default: z.boolean(),
});

const menuOptionGroupSchema = z.object({
  id: z.string(),
  key: z.string(),
  name_en: z.string(),
  name_hi: z.string(),
  min_select: z.number().int(),
  max_select: z.number().int(),
  options: z.array(menuOptionSchema),
});

const menuItemSchema = z.object({
  id: z.string(),
  slug: z.string(),
  category_id: z.string(),
  name_en: z.string(),
  name_hi: z.string(),
  aliases: z.array(z.string()),
  description: z.string(),
  price_paise: z.number().int(),
  is_veg: z.boolean(),
  is_jain: z.boolean(),
  spice_level: z.number().int(),
  allergens_listed: z.array(z.string()),
  available: z.boolean(),
  option_groups: z.array(menuOptionGroupSchema),
});

const menuSchema = z.object({
  restaurant: z.object({
    slug: z.string(),
    name: z.string(),
    currency: z.literal("INR"),
    tax_rate_bps: z.number().int(),
    packaging_fee_paise: z.number().int(),
  }),
  categories: z.array(
    z.object({
      id: z.string(),
      slug: z.string(),
      name_en: z.string(),
      name_hi: z.string(),
      items: z.array(menuItemSchema),
    }),
  ),
});

const stageLatencySchema = z.object({
  n: z.number().int(),
  p50: z.number().nullable(),
  p95: z.number().nullable(),
});

const callSummarySchema = z.object({
  id: z.string(),
  pipeline: z.string(),
  channel: z.string(),
  table_number: z.number().int().nullable(),
  started_at: z.string(),
  ended_at: z.string().nullable(),
  consent_played: z.boolean(),
  outcome: z.string().nullable(),
  cart_id: z.string().nullable(),
  recording_path: z.string().nullable(),
  turns: z.number().int(),
  latency_marks: z.array(z.record(z.string(), z.unknown())),
  cost_estimate_paise: z.number().int().nullable(),
  script_id: z.string().nullable(),
  line: z.string(),
  flagged_for_review: z.boolean().default(false),
  review_note: z.string().nullable().default(null),
  flagged_at: z.string().nullable().default(null),
});

const callLogSchema = z.object({
  calls: z.array(callSummarySchema),
  latency_ms: z.record(z.string(), stageLatencySchema),
});

const callUsageSchema = z.object({
  prices_as_of: z.string(),
  usd_inr: z.number(),
  lines: z.array(
    z.object({
      item: z.string(),
      engine: z.string(),
      quantity: z.number(),
      unit: z.string(),
      inr: z.number().nullable(),
    }),
  ),
});

const callDetailSchema = callSummarySchema.extend({
  usage: callUsageSchema.nullable().default(null),
  summary: z.string().nullable().default(null),
  transcript: z.array(
    z.object({
      seq: z.number().int(),
      role: z.string(),
      text: z.string(),
    }),
  ),
});

const dashboardSummarySchema = z.object({
  business_date: z.string(),
  orders_today: z.number().int(),
  by_status: z.record(z.string(), z.number().int()),
  paid_orders_today: z.number().int(),
  test_revenue_paise_today: z.number().int(),
  gross_orders_paise_today: z.number().int(),
  calls_today: z.number().int(),
  latency_ms: z.record(z.string(), stageLatencySchema),
});

const n8nDedupeSchema = z.object({
  duplicate: z.boolean(),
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

const demoPassSchema = z.object({ token: z.string(), expires_in_s: z.number().int() });

const demoInviteListSchema = z.object({
  invites: z.array(
    z.object({
      id: z.string(),
      label: z.string(),
      calls_per_day: z.number().int(),
      calls_today: z.number().int(),
      expires_at: z.string(),
      revoked: z.boolean(),
    }),
  ),
  committed_paise_today: z.number().int(),
  daily_spend_paise: z.number().int(),
  paused: z.boolean(),
});

const newInviteSchema = z.object({ id: z.string(), code: z.string() });

export type DemoPass = z.infer<typeof demoPassSchema>;
export type DemoInviteList = z.infer<typeof demoInviteListSchema>;
export type NewInvite = z.infer<typeof newInviteSchema>;
export type CoreOrder = z.infer<typeof orderSchema>;
export type CoreStaffOrder = z.infer<typeof staffOrderSchema>;
export type CoreOrderList = z.infer<typeof orderListSchema>;
export type CoreOutboxEventList = z.infer<typeof outboxEventListSchema>;
export type CoreMenu = z.infer<typeof menuSchema>;
export type CoreMenuItem = z.infer<typeof menuItemSchema>;
export type CoreCallSummary = z.infer<typeof callSummarySchema>;
export type CoreCallLog = z.infer<typeof callLogSchema>;
export type CoreCallDetail = z.infer<typeof callDetailSchema>;
export type CoreDashboardSummary = z.infer<typeof dashboardSummarySchema>;
export type CoreN8nDedupe = z.infer<typeof n8nDedupeSchema>;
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
  listOrders(input?: {
    status?: string;
    since?: string;
    today_only?: boolean;
    limit?: number;
  }): Promise<CoreOrderList>;
  transitionOrder(
    orderId: string,
    input: { to: string; expected_version: number },
  ): Promise<CoreStaffOrder>;
  listEvents(afterId: number, limit?: number): Promise<CoreOutboxEventList>;
  getMenu(): Promise<CoreMenu>;
  setItemAvailability(itemId: string, available: boolean): Promise<CoreMenuItem>;
  listCalls(input?: {
    limit?: number;
    pipeline?: "A" | "B" | "C";
    flagged?: boolean;
    line?: "browser" | "phone";
  }): Promise<CoreCallLog>;
  getCall(callId: string): Promise<CoreCallDetail>;
  flagCall(callId: string, input: { flagged: boolean; note?: string | null }): Promise<CoreCallSummary>;
  getDashboardSummary(): Promise<CoreDashboardSummary>;
  dedupeN8nEvent(eventId: string): Promise<CoreN8nDedupe>;
  issueDemoPass(code: string): Promise<DemoPass>;
  listInvites(): Promise<DemoInviteList>;
  createInvite(input: { label: string; calls_per_day: number; days: number }): Promise<NewInvite>;
  revokeInvite(id: string): Promise<void>;
}

export class CoreApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly code?: string,
    public readonly details?: Record<string, unknown>,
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

  listOrders(input: {
    status?: string;
    since?: string;
    today_only?: boolean;
    limit?: number;
  } = {}): Promise<CoreOrderList> {
    const qs = new URLSearchParams();
    if (input.status) qs.set("status", input.status);
    if (input.since) qs.set("since", input.since);
    if (input.today_only !== undefined) qs.set("today_only", String(input.today_only));
    if (input.limit !== undefined) qs.set("limit", String(input.limit));
    const suffix = qs.size > 0 ? `?${qs.toString()}` : "";
    return this.request("GET", `/orders${suffix}`, orderListSchema);
  }

  transitionOrder(
    orderId: string,
    input: { to: string; expected_version: number },
  ): Promise<CoreStaffOrder> {
    return this.request(
      "POST",
      `/orders/${encodeURIComponent(orderId)}/transitions`,
      staffOrderSchema,
      input,
    );
  }

  listEvents(afterId: number, limit = 200): Promise<CoreOutboxEventList> {
    return this.request(
      "GET",
      `/events?after_id=${encodeURIComponent(String(afterId))}&limit=${encodeURIComponent(String(limit))}`,
      outboxEventListSchema,
    );
  }

  getMenu(): Promise<CoreMenu> {
    return this.request("GET", "/menu", menuSchema);
  }

  setItemAvailability(itemId: string, available: boolean): Promise<CoreMenuItem> {
    return this.request(
      "PATCH",
      `/menu/items/${encodeURIComponent(itemId)}/availability`,
      menuItemSchema,
      { available },
    );
  }

  listCalls(input: {
    limit?: number;
    pipeline?: "A" | "B" | "C";
    flagged?: boolean;
    line?: "browser" | "phone";
  } = {}): Promise<CoreCallLog> {
    const qs = new URLSearchParams();
    if (input.limit !== undefined) qs.set("limit", String(input.limit));
    if (input.pipeline) qs.set("pipeline", input.pipeline);
    if (input.flagged !== undefined) qs.set("flagged", String(input.flagged));
    if (input.line) qs.set("line", input.line);
    const suffix = qs.size > 0 ? `?${qs.toString()}` : "";
    return this.request("GET", `/calls${suffix}`, callLogSchema);
  }

  getCall(callId: string): Promise<CoreCallDetail> {
    return this.request("GET", `/calls/${encodeURIComponent(callId)}`, callDetailSchema);
  }

  flagCall(
    callId: string,
    input: { flagged: boolean; note?: string | null },
  ): Promise<CoreCallSummary> {
    return this.request(
      "PATCH",
      `/calls/${encodeURIComponent(callId)}/flag`,
      callSummarySchema,
      input,
    );
  }

  getDashboardSummary(): Promise<CoreDashboardSummary> {
    return this.request("GET", "/dashboard/summary", dashboardSummarySchema);
  }

  dedupeN8nEvent(eventId: string): Promise<CoreN8nDedupe> {
    return this.request("POST", "/webhooks/n8n/dedupe", n8nDedupeSchema, { event_id: eventId });
  }

  issueDemoPass(code: string): Promise<DemoPass> {
    return this.request("POST", "/demo/passes", demoPassSchema, { code });
  }

  listInvites(): Promise<DemoInviteList> {
    return this.request("GET", "/demo/invites", demoInviteListSchema);
  }

  createInvite(input: { label: string; calls_per_day: number; days: number }): Promise<NewInvite> {
    return this.request("POST", "/demo/invites", newInviteSchema, input);
  }

  async revokeInvite(id: string): Promise<void> {
    await this.request("DELETE", `/demo/invites/${encodeURIComponent(id)}`, z.undefined());
  }

  private async request<T>(
    method: "GET" | "POST" | "PATCH" | "DELETE",
    path: string,
    schema: z.ZodType<T>,
    body?: Record<string, unknown>,
  ): Promise<T> {
    const headers: Record<string, string> = {
      ...outboundHeaders(),
      authorization: `Bearer ${this.token}`,
    };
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
          ? (json as { error?: { code?: string; message?: string; details?: Record<string, unknown> } }).error
          : undefined;
      throw new CoreApiError(
        errDetail?.message ?? `core ${method} ${path} returned HTTP ${String(res.status)}`,
        res.status,
        errDetail?.code,
        errDetail?.details,
      );
    }
    return schema.parse(json);
  }
}
