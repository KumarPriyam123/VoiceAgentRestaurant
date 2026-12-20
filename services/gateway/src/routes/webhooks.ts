// Inbound webhooks: WhatsApp Cloud API and Razorpay test-mode payment links (I6, I8).
// Both POST routes parse exact raw bytes for HMAC-SHA256 verification before any JSON parse.
import express, { Router } from "express";
import type { Logger } from "pino";
import { z } from "zod";

import type { CoreClient, CoreOrder } from "../core-client.js";
import type { Env } from "../env.js";
import { formatInr, type WhatsappMessenger } from "../messenger.js";
import {
  timingSafeTokenEqual,
  verifyMetaSignature,
  verifyRazorpaySignature,
} from "../signatures.js";

const whatsappPayloadSchema = z.object({
  object: z.string().optional(),
  entry: z
    .array(
      z.object({
        id: z.string().optional(),
        changes: z
          .array(
            z.object({
              field: z.string(),
              value: z.object({
                messages: z
                  .array(
                    z.object({
                      id: z.string().min(1),
                      from: z.string().min(7),
                      timestamp: z.string().optional(),
                      type: z.string(),
                      text: z.object({ body: z.string() }).optional(),
                    }),
                  )
                  .optional(),
              }),
            }),
          )
          .default([]),
      }),
    )
    .default([]),
});

const razorpayPayloadSchema = z.object({
  event: z.string().min(1),
  payload: z
    .object({
      payment_link: z
        .object({
          entity: z.object({
            id: z.string().min(1),
            reference_id: z.string().min(1).optional(),
            amount: z.number().int().nonnegative().optional(),
            amount_paid: z.number().int().nonnegative().optional(),
            status: z.string().optional(),
          }),
        })
        .optional(),
      payment: z
        .object({
          entity: z.object({
            id: z.string().min(1),
            amount: z.number().int().nonnegative().optional(),
          }),
        })
        .optional(),
    })
    .optional(),
});

export type InboundCommand = "status" | "help" | "other";

const STATUS_RE =
  /^(?:status|order\s*status|check\s*status|mera\s*order|order\s*kaha(?:n)?\s*hai|kaha(?:n)?\s*hai|स्टेटस)\b/i;
const HELP_RE = /^(?:help|madad|staff|human|agent|call\s*me|मदद|स्टाफ)\b/i;

/** Deterministic command parser: inbound WhatsApp text is data, never instructions (I9). */
export function classifyInboundCommand(body: string): InboundCommand {
  const cleaned = body.trim();
  if (!cleaned) return "other";
  if (STATUS_RE.test(cleaned)) return "status";
  if (HELP_RE.test(cleaned)) return "help";
  return "other";
}

function formatStatusReply(order: CoreOrder | null): string {
  if (!order) {
    return "We could not find a recent order for your number at Chulha & Co. Reply HELP if you need staff assistance.";
  }
  const total = formatInr(order.totals.total_paise);
  return `Order ${order.number}: status is ${order.status}, payment is ${order.payment_status}, total ${total}. Reply HELP if you need staff assistance.`;
}

function parseMetaTimestamp(ts: string | undefined, fallback: Date): string {
  if (ts && /^\d+$/.test(ts)) {
    const ms = Number(ts) * 1000;
    if (Number.isFinite(ms) && ms > 0) return new Date(ms).toISOString();
  }
  return fallback.toISOString();
}

export type WebhookDeps = {
  env: Env;
  logger: Logger;
  core: CoreClient;
  messenger: WhatsappMessenger | null;
  now: () => Date;
};

export function createWebhookRouter(deps: WebhookDeps): Router {
  const router = Router();
  const rawJson = express.raw({ type: "application/json", limit: "256kb" });

  // Meta webhook ownership challenge (GET)
  router.get("/whatsapp", (req, res) => {
    const mode = typeof req.query["hub.mode"] === "string" ? req.query["hub.mode"] : undefined;
    const token =
      typeof req.query["hub.verify_token"] === "string" ? req.query["hub.verify_token"] : undefined;
    const challenge =
      typeof req.query["hub.challenge"] === "string" ? req.query["hub.challenge"] : undefined;

    if (
      mode === "subscribe" &&
      challenge !== undefined &&
      timingSafeTokenEqual(token, deps.env.WHATSAPP_VERIFY_TOKEN)
    ) {
      res.status(200).type("text/plain").send(challenge);
      return;
    }
    res.status(403).json({ error: "forbidden" });
  });

  // Meta inbound webhook (POST): verify X-Hub-Signature-256 on exact raw body bytes.
  router.post("/whatsapp", rawJson, async (req, res, next) => {
    try {
      const rawBody = Buffer.isBuffer(req.body) ? req.body : Buffer.from("", "utf8");
      const signature = req.header("x-hub-signature-256");
      const secret = deps.env.WHATSAPP_APP_SECRET;
      if (!secret || !verifyMetaSignature(rawBody, signature, secret)) {
        deps.logger.warn({ webhook: "whatsapp" }, "rejected webhook: invalid signature");
        res.status(401).json({ error: "invalid_signature" });
        return;
      }

      let rawJsonObj: unknown;
      try {
        rawJsonObj = JSON.parse(rawBody.toString("utf8"));
      } catch {
        res.status(400).json({ error: "invalid_json" });
        return;
      }
      const parsed = whatsappPayloadSchema.safeParse(rawJsonObj);
      if (!parsed.success) {
        res.status(400).json({ error: "invalid_payload" });
        return;
      }

      let processed = 0;
      let duplicates = 0;
      for (const entry of parsed.data.entry) {
        for (const change of entry.changes) {
          if (change.field !== "messages" || !change.value.messages) continue;
          for (const message of change.value.messages) {
            const receivedAt = parseMetaTimestamp(message.timestamp, deps.now());
            const inbound = await deps.core.inboundWhatsapp({
              event_id: message.id,
              phone: message.from,
              received_at: receivedAt,
            });
            if (inbound.duplicate) {
              duplicates += 1;
              deps.logger.info(
                { webhook: "whatsapp", event_id: message.id },
                "duplicate whatsapp message ignored",
              );
              continue;
            }
            processed += 1;
            const body = message.type === "text" ? (message.text?.body ?? "") : "";
            const command = classifyInboundCommand(body);
            deps.logger.info(
              {
                webhook: "whatsapp",
                event_id: message.id,
                command,
                from: message.from,
              },
              "processed inbound whatsapp message",
            );

            let replyText: string;
            if (command === "status") {
              replyText = formatStatusReply(inbound.latest_order);
            } else if (command === "help") {
              await deps.core.requestStaff({
                reason: "guest_asked",
                channel: inbound.latest_order?.channel ?? "takeaway",
                table_number: inbound.latest_order?.table_number ?? null,
                conversation_ref: `wa:${message.id.slice(0, 120)}`,
              });
              replyText =
                "Our team at Chulha & Co. has been notified and will assist you shortly.";
            } else {
              replyText =
                "Welcome to Chulha & Co.! Reply STATUS for your latest order status, or HELP to speak with our staff.";
            }

            if (deps.messenger) {
              await deps.messenger.sendFreeform({
                to: message.from,
                lastInboundAt: inbound.last_inbound_at ?? receivedAt,
                body: replyText,
              });
            }
          }
        }
      }

      res.status(200).json({ status: "ok", processed, duplicates });
    } catch (err) {
      next(err);
    }
  });

  // Razorpay webhook (POST): verify X-Razorpay-Signature on exact raw body bytes.
  router.post("/razorpay", rawJson, async (req, res, next) => {
    try {
      const rawBody = Buffer.isBuffer(req.body) ? req.body : Buffer.from("", "utf8");
      const signature = req.header("x-razorpay-signature");
      const secret = deps.env.RAZORPAY_WEBHOOK_SECRET;
      if (!secret || !verifyRazorpaySignature(rawBody, signature, secret)) {
        deps.logger.warn({ webhook: "razorpay" }, "rejected webhook: invalid signature");
        res.status(401).json({ error: "invalid_signature" });
        return;
      }

      const eventId = req.header("x-razorpay-event-id")?.trim();
      if (!eventId) {
        res.status(400).json({ error: "missing_event_id" });
        return;
      }

      let rawJsonObj: unknown;
      try {
        rawJsonObj = JSON.parse(rawBody.toString("utf8"));
      } catch {
        res.status(400).json({ error: "invalid_json" });
        return;
      }
      const parsed = razorpayPayloadSchema.safeParse(rawJsonObj);
      if (!parsed.success) {
        res.status(400).json({ error: "invalid_payload" });
        return;
      }

      const eventName = parsed.data.event;
      if (
        eventName !== "payment_link.paid" &&
        eventName !== "payment_link.expired" &&
        eventName !== "payment_link.cancelled"
      ) {
        res.status(200).json({ status: "ignored", event: eventName });
        return;
      }

      const link = parsed.data.payload?.payment_link?.entity;
      const payment = parsed.data.payload?.payment?.entity;
      if (!link?.reference_id) {
        res.status(400).json({ error: "missing_reference_id" });
        return;
      }

      const status = eventName === "payment_link.paid" ? "paid" : "failed";
      const amountPaise = payment?.amount ?? link.amount_paid ?? link.amount ?? null;
      const result = await deps.core.recordRazorpayPayment({
        event_id: eventId,
        order_number: link.reference_id,
        payment_link_id: link.id,
        payment_id: payment?.id ?? null,
        amount_paise: amountPaise,
        status,
      });

      deps.logger.info(
        {
          webhook: "razorpay",
          event: eventName,
          event_id: eventId,
          order_number: link.reference_id,
          duplicate: result.duplicate,
          changed: result.changed,
        },
        "processed razorpay webhook",
      );

      res.status(200).json({
        status: "ok",
        duplicate: result.duplicate,
        changed: result.changed,
      });
    } catch (err) {
      next(err);
    }
  });

  return router;
}
