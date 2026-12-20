// In-memory fakes for gateway unit tests (never make network calls).
import { Writable } from "node:stream";

import { createApp, type GatewayDeps } from "../src/app.js";
import type {
  CoreClient,
  CoreOrder,
  InboundWhatsappResponse,
  MarkedNotification,
  PaymentWebhookResponse,
  SavedPaymentLink,
  StaffRequestResponse,
  WhatsappTarget,
} from "../src/core-client.js";
import { loadEnv, type Env } from "../src/env.js";
import { createLogger } from "../src/logger.js";
import type {
  CreatedPaymentLink,
  CreatePaymentLinkRequest,
  RazorpayClient,
} from "../src/razorpay.js";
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
    ...overrides.env,
  });
  const core = new FakeCoreClient();
  const whatsapp = new FakeWhatsappClient();
  const razorpay = new FakeRazorpayClient();
  const app = createApp(env, createLogger("INFO", sink), {
    core,
    whatsapp,
    razorpay,
    now: () => new Date("2026-12-21T10:00:00Z"),
    ...overrides.deps,
  });
  return { app, env, core, whatsapp, razorpay, lines, rawLines };
}
