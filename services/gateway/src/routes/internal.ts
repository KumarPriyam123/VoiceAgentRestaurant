// Internal outbox event consumer: core relay -> gateway (WhatsApp + Razorpay test links).
// Every consumer action is idempotent against retries.
import express, { Router } from "express";
import type { Logger } from "pino";
import { z } from "zod";

import type { CoreClient } from "../core-client.js";
import type { Env } from "../env.js";
import type { WhatsappMessenger } from "../messenger.js";
import type { RazorpayClient } from "../razorpay.js";
import { timingSafeTokenEqual, verifyOrderbolSignature } from "../signatures.js";
import type { TelegramClient } from "../telegram.js";

const eventEnvelopeSchema = z.object({
  event_id: z.number().int().positive(),
  aggregate_type: z.string().min(1),
  aggregate_id: z.string().min(1),
  event_type: z.string().min(1),
  payload: z.record(z.string(), z.unknown()),
  created_at: z.string().min(1),
});

const notifyBodySchema = z.discriminatedUnion("kind", [
  z.object({
    event_id: z.string().min(1).max(256),
    kind: z.literal("order_status"),
    order_id: z.uuid(),
    status: z.enum(["accepted", "preparing", "ready", "cancelled"]),
  }),
  z.object({
    event_id: z.string().min(1).max(256),
    kind: z.literal("abandoned_cart_nudge"),
    cart_id: z.uuid(),
  }),
  z.object({
    event_id: z.string().min(1).max(256),
    kind: z.literal("daily_digest"),
    business_date: z.string().min(4).max(32),
    summary_text: z.string().min(1).max(2000),
  }),
  z.object({
    event_id: z.string().min(1).max(256),
    kind: z.literal("error_alert"),
    workflow_name: z.string().min(1).max(200),
    execution_id: z.string().min(1).max(128),
    node_name: z.string().max(200).optional(),
    message: z.string().min(1).max(1000),
  }),
]);

export type InternalEventsDeps = {
  env: Env;
  logger: Logger;
  core: CoreClient;
  messenger: WhatsappMessenger | null;
  razorpay: RazorpayClient | null;
  telegram: TelegramClient | null;
  now: () => Date;
};

function bearerToken(header: string | undefined): string | undefined {
  if (!header) return undefined;
  const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
  return match?.[1];
}

export function createInternalRouter(deps: InternalEventsDeps): Router {
  const router = Router();
  const rawJson = express.raw({ type: "application/json", limit: "128kb" });
  const parseJson = express.json({ limit: "128kb" });

  // HMAC-signed notification endpoint called by n8n workflows (P11, I8).
  // Signature is checked over exact raw bytes; every trigger is deduplicated in core.
  router.post("/notify", rawJson, async (req, res, next) => {
    try {
      const secret = deps.env.N8N_WEBHOOK_SECRET;
      if (!secret) {
        res.status(503).json({ error: "n8n_webhook_unconfigured" });
        return;
      }
      const rawBody = Buffer.isBuffer(req.body) ? req.body : Buffer.from("", "utf8");
      const signature = req.header("x-orderbol-signature");
      if (!verifyOrderbolSignature(rawBody, signature, secret)) {
        deps.logger.warn({ route: "/internal/notify" }, "rejected n8n notify: invalid signature");
        res.status(401).json({ error: "invalid_signature" });
        return;
      }
      let jsonObj: unknown;
      try {
        jsonObj = JSON.parse(rawBody.toString("utf8"));
      } catch {
        res.status(400).json({ error: "invalid_json" });
        return;
      }
      const parsed = notifyBodySchema.safeParse(jsonObj);
      if (!parsed.success) {
        res.status(400).json({ error: "invalid_payload" });
        return;
      }
      const payload = parsed.data;
      // A missing provider is reported before the event is used up (deduped or claimed),
      // so the retry after the configuration is fixed still sends the message.
      const isProd = deps.env.APP_ENV === "prod";

      if (payload.kind === "order_status") {
        const target = await deps.core.getWhatsappTarget(payload.order_id);
        if (!target.consented || !target.phone) {
          res.status(200).json({ status: "skipped", reason: "no_whatsapp_consent" });
          return;
        }
        if (isProd && !deps.messenger) {
          res.status(503).json({ error: "whatsapp_not_configured" });
          return;
        }
        const dedupe = await deps.core.dedupeN8nEvent(payload.event_id);
        if (dedupe.duplicate) {
          res.status(200).json({ status: "duplicate", kind: payload.kind });
          return;
        }
        if (!deps.messenger) {
          deps.logger.info(
            {
              kind: payload.kind,
              event_id: payload.event_id,
              order_number: target.order.number,
              status: payload.status,
              to: target.phone,
            },
            "dry-run order status template (whatsapp not configured in dev)",
          );
          res.status(200).json({
            status: "dry_run",
            kind: payload.kind,
            order_number: target.order.number,
          });
          return;
        }
        const sent = await deps.messenger.sendOrderStatusUpdate(target, payload.status);
        deps.logger.info(
          {
            kind: payload.kind,
            event_id: payload.event_id,
            order_number: target.order.number,
            status: payload.status,
            to: target.phone,
            message_id: sent.messageId,
          },
          "sent order status template on whatsapp",
        );
        res.status(200).json({ status: "sent", kind: payload.kind, message_id: sent.messageId });
        return;
      }

      if (payload.kind === "abandoned_cart_nudge") {
        if (isProd && !deps.messenger) {
          res.status(503).json({ error: "whatsapp_not_configured" });
          return;
        }
        // Core atomically dedupes event_id, verifies consent, and stamps abandoned_nudged_at.
        const claim = await deps.core.claimCartNudge(payload.cart_id, payload.event_id);
        if (!claim.claimed || !claim.phone) {
          res.status(200).json({ status: "skipped", reason: claim.reason, kind: payload.kind });
          return;
        }
        if (!deps.messenger) {
          deps.logger.info(
            {
              kind: payload.kind,
              event_id: payload.event_id,
              cart_id: payload.cart_id,
              item_count: claim.item_count,
              to: claim.phone,
            },
            "dry-run abandoned cart nudge (whatsapp not configured in dev)",
          );
          res.status(200).json({ status: "dry_run", kind: payload.kind, cart_id: payload.cart_id });
          return;
        }
        const sent = await deps.messenger.sendAbandonedCartNudge({
          phone: claim.phone,
          itemCount: claim.item_count,
          totalPaise: claim.total_paise,
        });
        deps.logger.info(
          {
            kind: payload.kind,
            event_id: payload.event_id,
            cart_id: payload.cart_id,
            to: claim.phone,
            message_id: sent.messageId,
          },
          "sent abandoned cart nudge template on whatsapp",
        );
        res.status(200).json({ status: "sent", kind: payload.kind, message_id: sent.messageId });
        return;
      }

      if (payload.kind === "daily_digest") {
        const ownerWhatsapp = deps.messenger !== null && Boolean(deps.env.OWNER_WHATSAPP_PHONE);
        if (isProd && !deps.telegram && !ownerWhatsapp) {
          res.status(503).json({ error: "owner_channel_not_configured" });
          return;
        }
        const dedupe = await deps.core.dedupeN8nEvent(payload.event_id);
        if (dedupe.duplicate) {
          res.status(200).json({ status: "duplicate", kind: payload.kind });
          return;
        }
        const channels: string[] = [];
        if (deps.telegram) {
          await deps.telegram.sendMessage(
            `OrderBol Daily Digest (${payload.business_date})\n${payload.summary_text}`,
          );
          channels.push("telegram");
        }
        if (deps.messenger && deps.env.OWNER_WHATSAPP_PHONE) {
          await deps.messenger.sendDailyDigest({
            phone: deps.env.OWNER_WHATSAPP_PHONE,
            businessDate: payload.business_date,
            summaryText: payload.summary_text,
          });
          channels.push("whatsapp");
        }
        if (channels.length === 0) {
          deps.logger.info(
            { kind: payload.kind, event_id: payload.event_id, business_date: payload.business_date },
            "dry-run daily digest (no owner channel configured in dev)",
          );
          res.status(200).json({ status: "dry_run", kind: payload.kind });
          return;
        }
        deps.logger.info(
          {
            kind: payload.kind,
            event_id: payload.event_id,
            business_date: payload.business_date,
            channels,
          },
          "sent daily owner digest",
        );
        res.status(200).json({ status: "sent", kind: payload.kind, channels });
        return;
      }

      // error_alert
      if (isProd && !deps.telegram) {
        res.status(503).json({ error: "telegram_not_configured" });
        return;
      }
      const dedupe = await deps.core.dedupeN8nEvent(payload.event_id);
      if (dedupe.duplicate) {
        res.status(200).json({ status: "duplicate", kind: payload.kind });
        return;
      }
      const alertText = [
        `OrderBol n8n workflow error: ${payload.workflow_name}`,
        `Execution: ${payload.execution_id}`,
        ...(payload.node_name ? [`Node: ${payload.node_name}`] : []),
        `Message: ${payload.message}`,
      ].join("\n");
      if (!deps.telegram) {
        deps.logger.error(
          {
            kind: payload.kind,
            event_id: payload.event_id,
            workflow_name: payload.workflow_name,
            execution_id: payload.execution_id,
            node_name: payload.node_name,
          },
          "dry-run n8n error alert (telegram not configured in dev)",
        );
        res.status(200).json({ status: "dry_run", kind: payload.kind });
        return;
      }
      const sent = await deps.telegram.sendMessage(alertText);
      deps.logger.info(
        {
          kind: payload.kind,
          event_id: payload.event_id,
          workflow_name: payload.workflow_name,
          message_id: sent.messageId,
        },
        "sent n8n error alert to telegram",
      );
      res.status(200).json({ status: "sent", kind: payload.kind, message_id: sent.messageId });
    } catch (err) {
      next(err);
    }
  });

  router.post("/events", parseJson, async (req, res, next) => {
    try {
      const expected = deps.env.INTERNAL_TOKEN_CORE;
      if (!expected) {
        res.status(503).json({ error: "internal_auth_unconfigured" });
        return;
      }
      const provided = bearerToken(req.header("authorization"));
      if (!timingSafeTokenEqual(provided, expected)) {
        res.status(401).json({ error: "unauthorized" });
        return;
      }

      const parsed = eventEnvelopeSchema.safeParse(req.body);
      if (!parsed.success) {
        res.status(400).json({ error: "invalid_event" });
        return;
      }

      const event = parsed.data;
      if (event.event_type === "order.placed" || event.event_type === "order.contact_attached") {
        const orderId =
          typeof event.payload.order_id === "string"
            ? event.payload.order_id
            : event.aggregate_id;
        const target = await deps.core.getWhatsappTarget(orderId);
        if (!target.consented || !target.phone) {
          res.status(200).json({ status: "skipped", reason: "no_whatsapp_consent" });
          return;
        }
        if (target.placed_notified_at !== null) {
          res.status(200).json({ status: "skipped", reason: "already_notified" });
          return;
        }
        if (!deps.razorpay || !deps.messenger) {
          res.status(503).json({ error: "providers_not_configured" });
          return;
        }

        let paymentLinkUrl = target.payment_link_url;
        if (!paymentLinkUrl) {
          const expireByUnix =
            Math.floor(deps.now().getTime() / 1000) + deps.env.PAYMENT_LINK_TTL_SECONDS;
          const created = await deps.razorpay.createPaymentLink({
            amountPaise: target.order.totals.total_paise,
            orderNumber: target.order.number,
            description: `Chulha & Co. order ${target.order.number}`,
            expireByUnix,
          });
          const saved = await deps.core.savePaymentLink(orderId, {
            payment_link_id: created.id,
            payment_link_url: created.shortUrl,
            expires_at: new Date(created.expireByUnix * 1000).toISOString(),
          });
          paymentLinkUrl = saved.payment_link_url;
        }

        const sent = await deps.messenger.sendOrderConfirmation(target, paymentLinkUrl);
        await deps.core.markNotified(orderId, "placed");
        deps.logger.info(
          {
            event_id: event.event_id,
            order_number: target.order.number,
            to: target.phone,
            message_id: sent.messageId,
          },
          "sent order confirmation template on whatsapp",
        );
        res.status(200).json({ status: "sent", kind: "placed", message_id: sent.messageId });
        return;
      }

      if (event.event_type === "order.paid") {
        const orderId =
          typeof event.payload.order_id === "string"
            ? event.payload.order_id
            : event.aggregate_id;
        const target = await deps.core.getWhatsappTarget(orderId);
        if (!target.consented || !target.phone) {
          res.status(200).json({ status: "skipped", reason: "no_whatsapp_consent" });
          return;
        }
        if (target.paid_notified_at !== null) {
          res.status(200).json({ status: "skipped", reason: "already_notified" });
          return;
        }
        if (!deps.messenger) {
          res.status(503).json({ error: "whatsapp_not_configured" });
          return;
        }

        const sent = await deps.messenger.sendPaymentReceived(target);
        await deps.core.markNotified(orderId, "paid");
        deps.logger.info(
          {
            event_id: event.event_id,
            order_number: target.order.number,
            to: target.phone,
            mode: sent.mode,
            message_id: sent.result.messageId,
          },
          "sent payment confirmation on whatsapp",
        );
        res.status(200).json({
          status: "sent",
          kind: "paid",
          mode: sent.mode,
          message_id: sent.result.messageId,
        });
        return;
      }

      res.status(200).json({ status: "ignored", event_type: event.event_type });
    } catch (err) {
      next(err);
    }
  });

  return router;
}
