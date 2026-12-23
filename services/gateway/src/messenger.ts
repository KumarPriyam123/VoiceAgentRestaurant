// Outbound WhatsApp messaging policy: enforces Meta's 24-hour customer service window.
// Never attempts free-form text outside the 24-hour window; always uses an approved
// utility template for order confirmation and for payment confirmation outside 24h.
import type { CoreOrder, WhatsappTarget } from "./core-client.js";
import { extractPaymentLinkSuffix } from "./razorpay.js";
import type { SendMessageResult, WhatsappClient } from "./whatsapp.js";

export const WINDOW_24H_MS = 24 * 60 * 60 * 1000;

export class WindowClosedError extends Error {
  constructor() {
    super("cannot send free-form WhatsApp text outside the 24-hour customer service window");
    this.name = "WindowClosedError";
  }
}

export function isWithin24hWindow(lastInboundAt: Date | string | null, now: Date): boolean {
  if (!lastInboundAt) return false;
  const ts = typeof lastInboundAt === "string" ? Date.parse(lastInboundAt) : lastInboundAt.getTime();
  if (Number.isNaN(ts)) return false;
  const elapsed = now.getTime() - ts;
  return elapsed >= 0 && elapsed < WINDOW_24H_MS;
}

/** Indian digit grouping: 52500 -> "₹525", 12345650 -> "₹1,23,456.50". */
export function formatInr(paise: number): string {
  if (paise < 0) return `-${formatInr(-paise)}`;
  const rupees = Math.floor(paise / 100);
  const rest = paise % 100;
  let digits = String(rupees);
  if (digits.length > 3) {
    let head = digits.slice(0, -3);
    const tail = digits.slice(-3);
    const groups: string[] = [];
    while (head.length > 2) {
      groups.unshift(head.slice(-2));
      head = head.slice(0, -2);
    }
    if (head) groups.unshift(head);
    digits = [...groups, tail].join(",");
  }
  return rest === 0 ? `₹${digits}` : `₹${digits}.${String(rest).padStart(2, "0")}`;
}

export function locationLabel(order: Pick<CoreOrder, "channel" | "table_number">): string {
  if (order.channel === "dine_in" && order.table_number !== null) {
    return `Table ${String(order.table_number)}`;
  }
  return "Takeaway pickup";
}

export type MessengerTemplates = {
  orderConfirmation: string;
  paymentReceived: string;
  orderStatus?: string;
  abandonedCartNudge?: string;
  dailyDigest?: string;
  languageCode: string;
};

export class WhatsappMessenger {
  constructor(
    private readonly client: WhatsappClient,
    private readonly templates: MessengerTemplates,
    private readonly now: () => Date = () => new Date(),
  ) {}

  /** Send a free-form reply ONLY inside the 24-hour customer service window. */
  async sendFreeform(params: {
    to: string;
    lastInboundAt: Date | string | null;
    body: string;
  }): Promise<SendMessageResult> {
    if (!isWithin24hWindow(params.lastInboundAt, this.now())) {
      throw new WindowClosedError();
    }
    return this.client.sendText({ to: params.to, body: params.body });
  }

  /** Business-initiated order confirmation: always uses the approved utility template. */
  async sendOrderConfirmation(
    target: Pick<WhatsappTarget, "order" | "phone">,
    paymentLinkUrl: string,
  ): Promise<SendMessageResult> {
    if (!target.phone) {
      throw new Error("cannot send order confirmation without a consented phone");
    }
    return this.client.sendTemplate({
      to: target.phone,
      name: this.templates.orderConfirmation,
      languageCode: this.templates.languageCode,
      bodyParams: [
        target.order.number,
        formatInr(target.order.totals.total_paise),
        locationLabel(target.order),
      ],
      buttonUrlSuffix: extractPaymentLinkSuffix(paymentLinkUrl),
    });
  }

  /** Payment received notification: free-form inside 24h window, template outside 24h. */
  async sendPaymentReceived(
    target: Pick<WhatsappTarget, "order" | "phone" | "last_inbound_at">,
  ): Promise<{ mode: "text" | "template"; result: SendMessageResult }> {
    if (!target.phone) {
      throw new Error("cannot send payment confirmation without a consented phone");
    }
    const total = formatInr(target.order.totals.total_paise);
    if (isWithin24hWindow(target.last_inbound_at, this.now())) {
      const result = await this.client.sendText({
        to: target.phone,
        body: `Payment received for order ${target.order.number} (${total}). Thank you for ordering from Chulha & Co.!`,
      });
      return { mode: "text", result };
    }
    const result = await this.client.sendTemplate({
      to: target.phone,
      name: this.templates.paymentReceived,
      languageCode: this.templates.languageCode,
      bodyParams: [target.order.number, total],
    });
    return { mode: "template", result };
  }

  /** Business-initiated order lifecycle update (accepted/preparing/ready/cancelled): template only. */
  async sendOrderStatusUpdate(
    target: Pick<WhatsappTarget, "order" | "phone">,
    status: string,
  ): Promise<SendMessageResult> {
    if (!target.phone) {
      throw new Error("cannot send order status update without a consented phone");
    }
    return this.client.sendTemplate({
      to: target.phone,
      name: this.templates.orderStatus ?? "order_status_update",
      languageCode: this.templates.languageCode,
      bodyParams: [target.order.number, status, locationLabel(target.order)],
    });
  }

  /** Abandoned-cart reminder to a consented guest: Meta files cart reminders under marketing. */
  async sendAbandonedCartNudge(params: {
    phone: string;
    itemCount: number;
    totalPaise: number;
  }): Promise<SendMessageResult> {
    return this.client.sendTemplate({
      to: params.phone,
      name: this.templates.abandonedCartNudge ?? "abandoned_cart_nudge",
      languageCode: this.templates.languageCode,
      bodyParams: [String(params.itemCount), formatInr(params.totalPaise)],
    });
  }

  /** Daily digest template to the configured owner WhatsApp number. */
  async sendDailyDigest(params: {
    phone: string;
    businessDate: string;
    summaryText: string;
  }): Promise<SendMessageResult> {
    return this.client.sendTemplate({
      to: params.phone,
      name: this.templates.dailyDigest ?? "daily_digest",
      languageCode: this.templates.languageCode,
      bodyParams: [params.businessDate, params.summaryText],
    });
  }
}
