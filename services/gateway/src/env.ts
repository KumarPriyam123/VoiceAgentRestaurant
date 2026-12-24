// Gateway settings: the only settings module for this service.
// Every key here must also appear in the repo-root .env.example (drift test).
import { z } from "zod";

const optionalString = z.preprocess(
  (v) => (v === "" ? undefined : v),
  z.string().min(1).optional(),
);

const optionalSecret = z.preprocess(
  (v) => (v === "" ? undefined : v),
  z.string().min(32).optional(),
);

const optionalRazorpayTestKey = z.preprocess(
  (v) => (v === "" ? undefined : v),
  z
    .string()
    .refine((v) => v.startsWith("rzp_test_"), {
      error: "must be a Razorpay test-mode key starting with rzp_test_ (I6)",
    })
    .optional(),
);

export const envSchema = z
  .object({
    APP_ENV: z.enum(["dev", "test", "prod"]).default("dev"),
    LOG_LEVEL: z.enum(["DEBUG", "INFO", "WARNING", "ERROR"]).default("INFO"),
    // Traces (P12): where spans go (OTLP over HTTP); empty: off. Share of traces kept.
    OTEL_EXPORTER_OTLP_ENDPOINT: z.preprocess((v) => (v === "" ? undefined : v), z.url().optional()),
    OTEL_TRACES_SAMPLER_ARG: z.coerce.number().min(0).max(1).default(1),
    CORE_URL: z.url().default("http://127.0.0.1:8001"),
    VOICE_URL: z.url().default("http://127.0.0.1:8004"),
    REDIS_URL: z.url().default("redis://127.0.0.1:46379/0"),
    // This service's token when calling core (INTERNAL_TOKEN_<CALLER>).
    INTERNAL_TOKEN_GATEWAY: z.string().min(32),
    // Core's bearer token when relaying outbox events to gateway /internal/events.
    INTERNAL_TOKEN_CORE: optionalSecret,

    // Staff console JWT verification + allowlists (P10).
    STAFF_JWT_SECRET: optionalSecret,
    STAFF_JWT_ISSUER: z.string().min(1).default("orderbol-web"),
    STAFF_JWT_AUDIENCE: z.string().min(1).default("orderbol-gateway"),
    STAFF_OWNER_EMAILS: z.string().default(""),
    STAFF_KITCHEN_EMAILS: z.string().default(""),
    EVALS_RESULTS_DIR: z.string().min(1).default("evals/results"),

    // Pages that may call the guest routes: the same ones that may open a call.
    VOICE_ALLOWED_ORIGINS: z.string().default("http://localhost:3000,http://127.0.0.1:3000"),
    // Proxies in front of this service (behind a load balancer: 1). With 0 nobody can claim
    // another address in X-Forwarded-For.
    TRUST_PROXY_HOPS: z.coerce.number().int().min(0).max(5).default(0),
    // Public demo (P14): a call needs an invite code and a passed bot check (Turnstile).
    DEMO_MODE: z.enum(["true", "false"]).default("false"),
    TURNSTILE_SECRET_KEY: optionalString,

    // WhatsApp Cloud API (Graph API version pinned; credentials optional until live check).
    WHATSAPP_GRAPH_VERSION: z
      .string()
      .regex(/^v\d+\.\d+$/)
      .default("v26.0"),
    WHATSAPP_PHONE_NUMBER_ID: optionalString,
    WHATSAPP_ACCESS_TOKEN: optionalString,
    WHATSAPP_APP_SECRET: optionalString,
    WHATSAPP_VERIFY_TOKEN: optionalString,
    WHATSAPP_ORDER_TEMPLATE: z.string().min(1).default("order_confirmation"),
    WHATSAPP_PAID_TEMPLATE: z.string().min(1).default("payment_received"),
    WHATSAPP_STATUS_TEMPLATE: z.string().min(1).default("order_status_update"),
    WHATSAPP_DIGEST_TEMPLATE: z.string().min(1).default("daily_digest"),
    WHATSAPP_TEMPLATE_LANG: z.string().min(2).default("en"),

    // n8n automations (P11): shared HMAC secret + optional owner alert targets.
    N8N_WEBHOOK_SECRET: optionalSecret,
    OWNER_WHATSAPP_PHONE: optionalString,
    TELEGRAM_BOT_TOKEN: optionalString,
    TELEGRAM_CHAT_ID: optionalString,

    // Razorpay test mode ONLY (I6).
    RAZORPAY_KEY_ID: optionalRazorpayTestKey,
    RAZORPAY_KEY_SECRET: optionalString,
    RAZORPAY_WEBHOOK_SECRET: optionalString,
    PAYMENT_LINK_TTL_SECONDS: z.coerce.number().int().min(900).max(86_400).default(1800),
  })
  .refine((env) => env.DEMO_MODE === "false" || env.TURNSTILE_SECRET_KEY !== undefined, {
    path: ["TURNSTILE_SECRET_KEY"],
    error: "is needed when DEMO_MODE is true",
  });

export type Env = z.infer<typeof envSchema>;

export class EnvError extends Error {}

/** Parse the environment. Error messages name keys, never values. */
export function loadEnv(source: Record<string, string | undefined> = process.env): Env {
  const result = envSchema.safeParse(source);
  if (!result.success) {
    const problems = result.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`);
    throw new EnvError(`invalid gateway environment:\n  ${problems.join("\n  ")}`);
  }
  return result.data;
}
