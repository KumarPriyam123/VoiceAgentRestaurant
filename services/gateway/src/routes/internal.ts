// Internal outbox event consumer: core relay -> gateway (WhatsApp + Razorpay test links).
// Every consumer action is idempotent against retries.
import express, { Router } from "express";
import type { Logger } from "pino";
import { z } from "zod";

import type { CoreClient } from "../core-client.js";
import type { Env } from "../env.js";
import type { WhatsappMessenger } from "../messenger.js";
import type { RazorpayClient } from "../razorpay.js";
import { timingSafeTokenEqual } from "../signatures.js";

const eventEnvelopeSchema = z.object({
  event_id: z.number().int().positive(),
  aggregate_type: z.string().min(1),
  aggregate_id: z.string().min(1),
  event_type: z.string().min(1),
  payload: z.record(z.string(), z.unknown()),
  created_at: z.string().min(1),
});

export type InternalEventsDeps = {
  env: Env;
  logger: Logger;
  core: CoreClient;
  messenger: WhatsappMessenger | null;
  razorpay: RazorpayClient | null;
  now: () => Date;
};

function bearerToken(header: string | undefined): string | undefined {
  if (!header) return undefined;
  const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
  return match?.[1];
}

export function createInternalRouter(deps: InternalEventsDeps): Router {
  const router = Router();
  router.use(express.json({ limit: "128kb" }));

  router.post("/events", async (req, res, next) => {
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
