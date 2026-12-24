// In-memory fakes for gateway unit tests (never make network calls).
import { Writable } from "node:stream";

import { ReadableStream } from "node:stream/web";

import { createApp, type GatewayDeps } from "../src/app.js";
import {
  CoreApiError,
  type CoreCallDetail,
  type CoreCallLog,
  type CoreCallSummary,
  type CoreClient,
  type CoreDashboardSummary,
  type CoreMenu,
  type CoreMenuItem,
  type CoreN8nDedupe,
  type CoreOrder,
  type CoreOrderList,
  type CoreOutboxEventList,
  type CoreStaffOrder,
  type DemoInviteList,
  type DemoPass,
  type InboundWhatsappResponse,
  type MarkedNotification,
  type NewInvite,
  type PaymentWebhookResponse,
  type SavedPaymentLink,
  type StaffRequestResponse,
  type WhatsappTarget,
} from "../src/core-client.js";
import { loadEnv, type Env } from "../src/env.js";
import type { OutboxEvent } from "../src/events-bus.js";
import { createLogger } from "../src/logger.js";
import type {
  CreatedPaymentLink,
  CreatePaymentLinkRequest,
  RazorpayClient,
} from "../src/razorpay.js";
import type { TelegramClient, TelegramSendResult } from "../src/telegram.js";
import type { VoiceClient, VoiceRecordingResponse } from "../src/voice-client.js";
import type {
  SendMessageResult,
  TemplateMessageRequest,
  TextMessageRequest,
  WhatsappClient,
} from "../src/whatsapp.js";

export const GATEWAY_TOKEN = "g".repeat(48);
export const CORE_TOKEN = "c".repeat(48);
export const WA_APP_SECRET = "wa-app-secret-for-tests-1234567890";
export const WA_VERIFY_TOKEN = "wa-verify-token-for-tests-12345678";
export const RZP_WEBHOOK_SECRET = "rzp-webhook-secret-for-tests-12345";
export const STAFF_JWT_SECRET = "j".repeat(48);
export const N8N_WEBHOOK_SECRET = "n".repeat(48);
export const OWNER_EMAIL = "owner@chulha.example";
export const KITCHEN_EMAIL = "chef@chulha.example";

export class FakeTelegramClient implements TelegramClient {
  messages: string[] = [];
  private seq = 0;

  sendMessage(text: string): Promise<TelegramSendResult> {
    this.messages.push(text);
    this.seq += 1;
    return Promise.resolve({ messageId: this.seq });
  }
}

export function sampleStaffOrder(overrides: Partial<CoreStaffOrder> = {}): CoreStaffOrder {
  const base = sampleOrder(overrides);
  return {
    ...base,
    lines: overrides.lines ?? [
      {
        item_id: "44444444-4444-4444-8444-444444444444",
        name_en: "Butter Chicken",
        name_hi: "बटर चिकन",
        qty: 1,
        unit_price_paise: 50000,
        options: [],
        line_total_paise: 50000,
      },
    ],
    updated_at: overrides.updated_at ?? base.created_at,
  };
}

export class FakeVoiceClient implements VoiceClient {
  recordings = new Map<string, Uint8Array>();
  calls = new Map<string, "active" | "ended">();
  down = false;

  deleteCall(callId: string): Promise<number> {
    if (this.down) return Promise.resolve(502);
    const call = this.calls.get(callId);
    if (call === "ended") this.calls.delete(callId);
    return Promise.resolve(call === undefined ? 404 : call === "active" ? 409 : 204);
  }

  setRecording(callId: string, track: "guest" | "assistant", bytes: Uint8Array): void {
    this.recordings.set(`${callId}:${track}`, bytes);
  }

  fetchRecording(
    callId: string,
    track: "guest" | "assistant",
    rangeHeader?: string,
  ): Promise<VoiceRecordingResponse> {
    const data = this.recordings.get(`${callId}:${track}`);
    if (!data) {
      return Promise.resolve({
        status: 404,
        contentType: "application/json",
        contentLength: null,
        contentRange: null,
        acceptRanges: null,
        body: null,
      });
    }
    let slice = data;
    let status = 200;
    let contentRange: string | null = null;
    if (rangeHeader) {
      const m = /^bytes=(\d+)-(\d*)$/.exec(rangeHeader);
      if (m) {
        const start = Number(m[1]);
        const end = m[2] ? Math.min(Number(m[2]), data.length - 1) : data.length - 1;
        slice = data.slice(start, end + 1);
        status = 206;
        contentRange = `bytes ${String(start)}-${String(end)}/${String(data.length)}`;
      }
    }
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(slice);
        controller.close();
      },
    });
    return Promise.resolve({
      status,
      contentType: "audio/wav",
      contentLength: String(slice.length),
      contentRange,
      acceptRanges: "bytes",
      body,
    });
  }
}

export function sampleOrder(overrides: Partial<CoreOrder> = {}): CoreOrder {
  return {
    id: "11111111-1111-4111-8111-111111111111",
    cart_id: "22222222-2222-4222-8222-222222222222",
    number: "CC-261221-001",
    status: "placed",
    payment_status: "pending",
    channel: "dine_in",
    table_number: 3,
    note: null,
    totals: {
      subtotal_paise: 50000,
      packaging_paise: 0,
      tax_paise: 2500,
      tax_rate_bps: 500,
      total_paise: 52500,
    },
    version: 1,
    created_at: "2026-12-21T10:00:00Z",
    ...overrides,
  };
}

export class FakeWhatsappClient implements WhatsappClient {
  templates: TemplateMessageRequest[] = [];
  texts: TextMessageRequest[] = [];
  private seq = 0;

  sendTemplate(req: TemplateMessageRequest): Promise<SendMessageResult> {
    this.templates.push(req);
    this.seq += 1;
    return Promise.resolve({ messageId: `wamid.tpl.${String(this.seq)}` });
  }

  sendText(req: TextMessageRequest): Promise<SendMessageResult> {
    this.texts.push(req);
    this.seq += 1;
    return Promise.resolve({ messageId: `wamid.txt.${String(this.seq)}` });
  }
}

export class FakeRazorpayClient implements RazorpayClient {
  created: CreatePaymentLinkRequest[] = [];
  private seq = 0;

  createPaymentLink(req: CreatePaymentLinkRequest): Promise<CreatedPaymentLink> {
    this.created.push(req);
    this.seq += 1;
    return Promise.resolve({
      id: `plink_test_${String(this.seq)}`,
      shortUrl: `https://rzp.io/i/testLink${String(this.seq)}`,
      status: "created",
      amountPaise: req.amountPaise,
      expireByUnix: req.expireByUnix,
      referenceId: req.orderNumber,
    });
  }
}

export class FakeCoreClient implements CoreClient {
  passCodes: string[] = [];
  passError: CoreApiError | null = null;
  invites: DemoInviteList["invites"] = [];

  issueDemoPass(code: string): Promise<DemoPass> {
    if (this.passError) return Promise.reject(this.passError);
    this.passCodes.push(code);
    return Promise.resolve({ token: `pass-${String(this.passCodes.length)}`, expires_in_s: 120 });
  }

  listInvites(): Promise<DemoInviteList> {
    return Promise.resolve({
      invites: this.invites,
      committed_paise_today: 0,
      daily_spend_paise: 30000,
      paused: false,
    });
  }

  createInvite(input: { label: string; calls_per_day: number; days: number }): Promise<NewInvite> {
    this.invites.push({
      id: "77777777-7777-4777-8777-777777777777",
      label: input.label,
      calls_per_day: input.calls_per_day,
      calls_today: 0,
      expires_at: "2027-01-07T10:00:00Z",
      revoked: false,
    });
    return Promise.resolve({ id: "77777777-7777-4777-8777-777777777777", code: "AAAA-BBBB-CCCC" });
  }

  revokeInvite(id: string): Promise<void> {
    this.invites = this.invites.map((i) => (i.id === id ? { ...i, revoked: true } : i));
    return Promise.resolve();
  }

  seenWebhooks = new Set<string>();
  inboundCalls: { event_id: string; phone: string; received_at: string }[] = [];
  paymentCalls: {
    event_id: string;
    order_number: string;
    payment_link_id: string | null;
    payment_id: string | null;
    amount_paise: number | null;
    status: "paid" | "failed";
  }[] = [];
  staffRequests: {
    reason: "guest_asked" | "other";
    channel: "dine_in" | "takeaway";
    table_number?: number | null;
    conversation_ref?: string;
  }[] = [];

  latestOrder: CoreOrder | null = sampleOrder();
  targets = new Map<string, WhatsappTarget>();

  setTarget(orderId: string, target: WhatsappTarget): void {
    this.targets.set(orderId, target);
  }

  inboundWhatsapp(input: {
    event_id: string;
    phone: string;
    received_at: string;
  }): Promise<InboundWhatsappResponse> {
    this.inboundCalls.push(input);
    const key = `whatsapp:${input.event_id}`;
    if (this.seenWebhooks.has(key)) {
      return Promise.resolve({
        duplicate: true,
        phone_hash: null,
        masked_phone: null,
        last_inbound_at: null,
        latest_order: null,
      });
    }
    this.seenWebhooks.add(key);
    return Promise.resolve({
      duplicate: false,
      phone_hash: "a".repeat(64),
      masked_phone: `**********${input.phone.slice(-2)}`,
      last_inbound_at: input.received_at,
      latest_order: this.latestOrder,
    });
  }

  recordRazorpayPayment(input: {
    event_id: string;
    order_number: string;
    payment_link_id: string | null;
    payment_id: string | null;
    amount_paise: number | null;
    status: "paid" | "failed";
  }): Promise<PaymentWebhookResponse> {
    this.paymentCalls.push(input);
    const key = `razorpay:${input.event_id}`;
    if (this.seenWebhooks.has(key)) {
      return Promise.resolve({ duplicate: true, changed: false, order: this.latestOrder });
    }
    this.seenWebhooks.add(key);
    if (this.latestOrder && this.latestOrder.payment_status !== input.status) {
      this.latestOrder = {
        ...this.latestOrder,
        payment_status: input.status,
        version: this.latestOrder.version + 1,
      };
      return Promise.resolve({ duplicate: false, changed: true, order: this.latestOrder });
    }
    return Promise.resolve({ duplicate: false, changed: false, order: this.latestOrder });
  }

  getWhatsappTarget(orderId: string): Promise<WhatsappTarget> {
    const target = this.targets.get(orderId);
    if (!target) {
      return Promise.reject(new Error(`unknown order ${orderId}`));
    }
    return Promise.resolve({ ...target });
  }

  savePaymentLink(
    orderId: string,
    input: { payment_link_id: string; payment_link_url: string; expires_at: string | null },
  ): Promise<SavedPaymentLink> {
    const target = this.targets.get(orderId);
    if (!target) return Promise.reject(new Error(`unknown order ${orderId}`));
    if (target.payment_link_id && target.payment_link_url) {
      return Promise.resolve({
        order_id: orderId,
        payment_link_id: target.payment_link_id,
        payment_link_url: target.payment_link_url,
        expires_at: target.payment_link_expires_at,
        created: false,
      });
    }
    target.payment_link_id = input.payment_link_id;
    target.payment_link_url = input.payment_link_url;
    target.payment_link_expires_at = input.expires_at;
    return Promise.resolve({
      order_id: orderId,
      payment_link_id: input.payment_link_id,
      payment_link_url: input.payment_link_url,
      expires_at: input.expires_at,
      created: true,
    });
  }

  markNotified(orderId: string, kind: "placed" | "paid"): Promise<MarkedNotification> {
    const target = this.targets.get(orderId);
    if (!target) return Promise.reject(new Error(`unknown order ${orderId}`));
    const now = "2026-12-21T10:01:00Z";
    if (kind === "placed") {
      const newly = target.placed_notified_at === null;
      target.placed_notified_at ??= now;
      return Promise.resolve({ order_id: orderId, kind, newly_marked: newly });
    }
    const newly = target.paid_notified_at === null;
    target.paid_notified_at ??= now;
    return Promise.resolve({ order_id: orderId, kind, newly_marked: newly });
  }

  requestStaff(input: {
    reason: "guest_asked" | "other";
    channel: "dine_in" | "takeaway";
    table_number?: number | null;
    conversation_ref?: string;
  }): Promise<StaffRequestResponse> {
    this.staffRequests.push(input);
    return Promise.resolve({
      request_id: "33333333-3333-4333-8333-333333333333",
      status: "open",
    });
  }

  staffOrders: CoreStaffOrder[] = [sampleStaffOrder()];
  outboxEvents: OutboxEvent[] = [];
  menuItems: CoreMenuItem[] = [
    {
      id: "44444444-4444-4444-8444-444444444444",
      slug: "butter-chicken",
      category_id: "55555555-5555-4555-8555-555555555555",
      name_en: "Butter Chicken",
      name_hi: "बटर चिकन",
      aliases: ["murgh makhani"],
      description: "Creamy tomato chicken curry.",
      price_paise: 42000,
      is_veg: false,
      is_jain: false,
      spice_level: 1,
      allergens_listed: ["dairy"],
      available: true,
      option_groups: [],
    },
  ];
  calls: CoreCallDetail[] = [
    {
      id: "66666666-6666-4666-8666-666666666666",
      pipeline: "A",
      channel: "dine_in",
      table_number: 3,
      started_at: "2026-12-21T09:50:00Z",
      ended_at: "2026-12-21T09:52:00Z",
      consent_played: true,
      outcome: "placed",
      cart_id: null,
      recording_path: "66666666-6666-4666-8666-666666666666",
      turns: 2,
      latency_marks: [{ turn: 1, speech_end: 1000, stt_final: 1320 }],
      cost_estimate_paise: 150,
      summary: "Wanted one butter chicken. The order was placed.",
      script_id: null,
      line: "browser",
      flagged_for_review: false,
      review_note: null,
      flagged_at: null,
      transcript: [
        { seq: 1, role: "guest", text: "ek butter chicken" },
        { seq: 2, role: "assistant", text: "Added one Butter Chicken." },
      ],
      usage: {
        prices_as_of: "2026-12-16",
        usd_inr: 93.0431,
        lines: [
          { item: "speech_to_text", engine: "scribe_v3", quantity: 42.5, unit: "seconds", inr: 0.275 },
          { item: "text_to_speech", engine: "new-model", quantity: 310, unit: "characters", inr: null },
        ],
      },
    },
  ];
  onListEvents?: (afterId: number) => Promise<CoreOutboxEventList>;

  listOrders(): Promise<CoreOrderList> {
    return Promise.resolve({
      orders: this.staffOrders,
      server_time: "2026-12-21T10:00:00Z",
    });
  }

  transitionOrder(
    orderId: string,
    input: { to: string; expected_version: number },
  ): Promise<CoreStaffOrder> {
    const idx = this.staffOrders.findIndex((o) => o.id === orderId);
    const current = idx === -1 ? undefined : this.staffOrders[idx];
    if (!current) return Promise.reject(new CoreApiError("no such order", 404, "ORDER_NOT_FOUND"));
    if (current.version !== input.expected_version) {
      return Promise.reject(
        new CoreApiError("the order changed since it was last read", 409, "VERSION_CONFLICT", {
          expected_version: input.expected_version,
          current_version: current.version,
          current_status: current.status,
        }),
      );
    }
    const updated: CoreStaffOrder = {
      ...current,
      status: input.to,
      version: current.version + 1,
      updated_at: "2026-12-21T10:01:00Z",
    };
    this.staffOrders[idx] = updated;
    return Promise.resolve(updated);
  }

  listEvents(afterId: number, limit = 200): Promise<CoreOutboxEventList> {
    if (this.onListEvents) return this.onListEvents(afterId);
    const filtered = this.outboxEvents
      .filter((e) => e.event_id > afterId)
      .sort((a, b) => a.event_id - b.event_id)
      .slice(0, limit);
    const latest = this.outboxEvents.reduce((max, e) => Math.max(max, e.event_id), 0);
    return Promise.resolve({ events: filtered, latest_event_id: latest });
  }

  getMenu(): Promise<CoreMenu> {
    return Promise.resolve({
      restaurant: {
        slug: "chulha-and-co",
        name: "Chulha & Co.",
        currency: "INR",
        tax_rate_bps: 500,
        packaging_fee_paise: 2000,
      },
      categories: [
        {
          id: "55555555-5555-4555-8555-555555555555",
          slug: "mains",
          name_en: "Mains",
          name_hi: "मेन कोर्स",
          items: this.menuItems,
        },
      ],
    });
  }

  setItemAvailability(itemId: string, available: boolean): Promise<CoreMenuItem> {
    const idx = this.menuItems.findIndex((i) => i.id === itemId);
    const existing = idx === -1 ? undefined : this.menuItems[idx];
    if (!existing) return Promise.reject(new CoreApiError("no such menu item", 404, "ITEM_NOT_FOUND"));
    const updated = { ...existing, available };
    this.menuItems[idx] = updated;
    return Promise.resolve(updated);
  }

  listCalls(
    input: { pipeline?: string; flagged?: boolean; line?: string } = {},
  ): Promise<CoreCallLog> {
    const filtered = this.calls.filter((c) => {
      if (input.pipeline && c.pipeline !== input.pipeline) return false;
      if (input.line && c.line !== input.line) return false;
      if (input.flagged !== undefined && c.flagged_for_review !== input.flagged) return false;
      return true;
    });
    return Promise.resolve({
      calls: filtered,
      latency_ms: { stt_ms: { n: 1, p50: 320, p95: 320 } },
    });
  }

  getCall(callId: string): Promise<CoreCallDetail> {
    const found = this.calls.find((c) => c.id === callId);
    if (!found) return Promise.reject(new CoreApiError("no such call", 404, "CALL_NOT_FOUND"));
    return Promise.resolve(found);
  }

  flagCall(callId: string, input: { flagged: boolean; note?: string | null }): Promise<CoreCallSummary> {
    const idx = this.calls.findIndex((c) => c.id === callId);
    const existing = idx === -1 ? undefined : this.calls[idx];
    if (!existing) return Promise.reject(new CoreApiError("no such call", 404, "CALL_NOT_FOUND"));
    const updated: CoreCallDetail = {
      ...existing,
      flagged_for_review: input.flagged,
      review_note: input.flagged ? (input.note ?? null) : null,
      flagged_at: input.flagged ? "2026-12-21T10:02:00Z" : null,
    };
    this.calls[idx] = updated;
    return Promise.resolve(updated);
  }

  getDashboardSummary(): Promise<CoreDashboardSummary> {
    return Promise.resolve({
      business_date: "2026-12-21",
      orders_today: 3,
      by_status: { placed: 2, ready: 1 },
      paid_orders_today: 1,
      test_revenue_paise_today: 52500,
      gross_orders_paise_today: 145000,
      calls_today: 1,
      latency_ms: { stt_ms: { n: 1, p50: 320, p95: 320 } },
    });
  }

  dedupeN8nEvent(eventId: string): Promise<CoreN8nDedupe> {
    const key = `n8n:${eventId}`;
    if (this.seenWebhooks.has(key)) return Promise.resolve({ duplicate: true });
    this.seenWebhooks.add(key);
    return Promise.resolve({ duplicate: false });
  }
}

export function makeTestGateway(overrides: {
  env?: Partial<Record<string, string>>;
  deps?: GatewayDeps;
} = {}): {
  app: ReturnType<typeof createApp>;
  env: Env;
  core: FakeCoreClient;
  whatsapp: FakeWhatsappClient;
  razorpay: FakeRazorpayClient;
  telegram: FakeTelegramClient;
  lines: Record<string, unknown>[];
  rawLines: string[];
} {
  const lines: Record<string, unknown>[] = [];
  const rawLines: string[] = [];
  const sink = new Writable({
    write(chunk: Buffer, _enc, cb) {
      for (const line of chunk.toString().split("\n")) {
        if (line.trim()) {
          rawLines.push(line);
          lines.push(JSON.parse(line) as Record<string, unknown>);
        }
      }
      cb();
    },
  });
  const env = loadEnv({
    INTERNAL_TOKEN_GATEWAY: GATEWAY_TOKEN,
    INTERNAL_TOKEN_CORE: CORE_TOKEN,
    WHATSAPP_APP_SECRET: WA_APP_SECRET,
    WHATSAPP_VERIFY_TOKEN: WA_VERIFY_TOKEN,
    RAZORPAY_WEBHOOK_SECRET: RZP_WEBHOOK_SECRET,
    STAFF_JWT_SECRET,
    N8N_WEBHOOK_SECRET,
    STAFF_OWNER_EMAILS: OWNER_EMAIL,
    STAFF_KITCHEN_EMAILS: KITCHEN_EMAIL,
    ...overrides.env,
  });
  const core = new FakeCoreClient();
  const whatsapp = new FakeWhatsappClient();
  const razorpay = new FakeRazorpayClient();
  const telegram = new FakeTelegramClient();
  const app = createApp(env, createLogger("INFO", sink), {
    core,
    whatsapp,
    razorpay,
    telegram,
    now: () => new Date("2026-12-21T10:00:00Z"),
    ...overrides.deps,
  });
  return { app, env, core, whatsapp, razorpay, telegram, lines, rawLines };
}
