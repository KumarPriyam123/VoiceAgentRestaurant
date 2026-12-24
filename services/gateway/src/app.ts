import { randomUUID } from "node:crypto";
import path from "node:path";

import express, { type ErrorRequestHandler, type Express } from "express";
import type { Logger } from "pino";

import { requestContext, safeId } from "./context.js";
import { TurnstileCheck, type BotCheck } from "./bot-check.js";
import { HttpCoreClient, type CoreClient } from "./core-client.js";
import type { Env } from "./env.js";
import { InMemoryEventsBus, type EventsBus } from "./events-bus.js";
import { WhatsappMessenger } from "./messenger.js";
import { InMemoryRateLimiter, type RateLimiter } from "./rate-limit.js";
import { HttpRazorpayClient, type RazorpayClient } from "./razorpay.js";
import { createGuestRouter } from "./routes/guest.js";
import { createInternalRouter } from "./routes/internal.js";
import { createStaffRouter } from "./routes/staff.js";
import { createWebhookRouter } from "./routes/webhooks.js";
import { HttpTelegramClient, type TelegramClient } from "./telegram.js";
import { traceRequests } from "./tracing.js";
import { HttpVoiceClient, type VoiceClient } from "./voice-client.js";
import { HttpWhatsappClient, type WhatsappClient } from "./whatsapp.js";

export const SERVICE = "gateway";

export type GatewayDeps = {
  core?: CoreClient;
  whatsapp?: WhatsappClient | null;
  razorpay?: RazorpayClient | null;
  telegram?: TelegramClient | null;
  voice?: VoiceClient | null;
  eventsBus?: EventsBus;
  evalsDir?: string;
  limiter?: RateLimiter;
  botCheck?: BotCheck | null;
  now?: () => Date;
};

function buildTelegramClient(env: Env): TelegramClient | null {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_CHAT_ID) return null;
  return new HttpTelegramClient(env.TELEGRAM_BOT_TOKEN, env.TELEGRAM_CHAT_ID);
}

function buildWhatsappClient(env: Env): WhatsappClient | null {
  if (!env.WHATSAPP_PHONE_NUMBER_ID || !env.WHATSAPP_ACCESS_TOKEN) return null;
  return new HttpWhatsappClient({
    phoneNumberId: env.WHATSAPP_PHONE_NUMBER_ID,
    accessToken: env.WHATSAPP_ACCESS_TOKEN,
    graphVersion: env.WHATSAPP_GRAPH_VERSION,
  });
}

function buildRazorpayClient(env: Env): RazorpayClient | null {
  if (!env.RAZORPAY_KEY_ID || !env.RAZORPAY_KEY_SECRET) return null;
  return new HttpRazorpayClient({
    keyId: env.RAZORPAY_KEY_ID,
    keySecret: env.RAZORPAY_KEY_SECRET,
  });
}

export function createApp(env: Env, logger: Logger, deps: GatewayDeps = {}): Express {
  const app = express();
  app.disable("x-powered-by");
  app.set("trust proxy", env.TRUST_PROXY_HOPS);

  const now = deps.now ?? (() => new Date());
  const core = deps.core ?? new HttpCoreClient(env.CORE_URL, env.INTERNAL_TOKEN_GATEWAY);
  const whatsapp = deps.whatsapp !== undefined ? deps.whatsapp : buildWhatsappClient(env);
  const razorpay = deps.razorpay !== undefined ? deps.razorpay : buildRazorpayClient(env);
  const telegram = deps.telegram !== undefined ? deps.telegram : buildTelegramClient(env);
  const voice =
    deps.voice !== undefined
      ? deps.voice
      : new HttpVoiceClient(env.VOICE_URL, env.INTERNAL_TOKEN_GATEWAY);
  const eventsBus = deps.eventsBus ?? new InMemoryEventsBus();
  const evalsDir = deps.evalsDir ?? path.resolve(process.cwd(), env.EVALS_RESULTS_DIR);
  const limiter = deps.limiter ?? new InMemoryRateLimiter(now);
  const botCheck =
    deps.botCheck !== undefined
      ? deps.botCheck
      : env.TURNSTILE_SECRET_KEY
        ? new TurnstileCheck(env.TURNSTILE_SECRET_KEY)
        : null;
  const messenger = whatsapp
    ? new WhatsappMessenger(
        whatsapp,
        {
          orderConfirmation: env.WHATSAPP_ORDER_TEMPLATE,
          paymentReceived: env.WHATSAPP_PAID_TEMPLATE,
          orderStatus: env.WHATSAPP_STATUS_TEMPLATE,
          dailyDigest: env.WHATSAPP_DIGEST_TEMPLATE,
          languageCode: env.WHATSAPP_TEMPLATE_LANG,
        },
        now,
      )
    : null;

  // Request context + one access log line per request.
  app.use((req, res, next) => {
    const requestId = safeId(req.headers["x-request-id"]) ?? randomUUID().replaceAll("-", "");
    const callId = safeId(req.headers["x-call-id"]);
    const started = performance.now();
    res.setHeader("x-request-id", requestId);
    res.setHeader("x-content-type-options", "nosniff");
    requestContext.run({ request_id: requestId, call_id: callId }, () => {
      res.on("finish", () => {
        logger.info(
          {
            method: req.method,
            path: req.path,
            status: res.statusCode,
            duration_ms: Math.round((performance.now() - started) * 100) / 100,
          },
          "request",
        );
      });
      next();
    });
  });

  app.use(traceRequests);

  app.get("/healthz", (_req, res) => {
    res.json({ status: "ok", service: SERVICE });
  });

  app.use("/guest", createGuestRouter({ env, logger, core, voice, limiter, botCheck }));
  app.use("/webhooks", createWebhookRouter({ env, logger, core, messenger, now }));
  app.use("/internal", createInternalRouter({ env, logger, core, messenger, razorpay, telegram, now }));
  app.use("/staff", createStaffRouter({ env, logger, core, eventsBus, voice, evalsDir, now }));

  app.use((_req, res) => {
    res.status(404).json({ error: "not_found" });
  });

  const onError: ErrorRequestHandler = (err: unknown, _req, res, _next) => {
    // The body parsers' own errors (not JSON, too large) are the caller's, not ours.
    const status = err instanceof Error && "status" in err ? err.status : undefined;
    if (typeof status === "number" && status >= 400 && status < 500) {
      res.status(status).json({ error: "invalid_request" });
      return;
    }
    logger.error({ err: err instanceof Error ? err.message : String(err) }, "unhandled error");
    res.status(500).json({ error: "internal_error" });
  };
  app.use(onError);

  return app;
}
