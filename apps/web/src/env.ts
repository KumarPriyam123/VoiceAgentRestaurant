// Web app server-side settings: the only settings module for this app.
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

export const envSchema = z.object({
  APP_ENV: z.enum(["dev", "test", "prod"]).default("dev"),
  LOG_LEVEL: z.enum(["DEBUG", "INFO", "WARNING", "ERROR"]).default("INFO"),
  // Traces (P12): where spans go (OTLP over HTTP); empty: off. Share of traces kept.
  OTEL_EXPORTER_OTLP_ENDPOINT: z.preprocess((v) => (v === "" ? undefined : v), z.url().optional()),
  OTEL_TRACES_SAMPLER_ARG: z.coerce.number().min(0).max(1).default(1),
  GATEWAY_URL: z.url().default("http://127.0.0.1:4000"),
  // The voice service's WebSocket base URL, as the guest's browser reaches it.
  VOICE_WS_URL: z.url({ protocol: /^wss?$/ }).default("ws://127.0.0.1:8004"),
  // Public demo (P14): a call needs an invite code and a passed bot check (Turnstile).
  DEMO_MODE: z.enum(["true", "false"]).default("false"),
  TURNSTILE_SITE_KEY: optionalString,
  // The gateway as the guest's browser reaches it (passes, deleting a call).
  PUBLIC_GATEWAY_URL: z.url().default("http://127.0.0.1:4000"),
  // Shown on the privacy page.
  PRIVACY_CONTACT_EMAIL: z.preprocess((v) => (v === "" ? undefined : v), z.email().optional()),
  RETENTION_DAYS: z.coerce.number().int().min(1).max(365).default(30),
  // Auth.js v5 + Google OAuth + staff gateway JWT signing (P10).
  AUTH_SECRET: optionalSecret,
  AUTH_TRUST_HOST: z.enum(["true", "false"]).default("true"),
  GOOGLE_CLIENT_ID: optionalString,
  GOOGLE_CLIENT_SECRET: optionalString,
  STAFF_JWT_SECRET: optionalSecret,
  STAFF_JWT_ISSUER: z.string().min(1).default("orderbol-web"),
  STAFF_JWT_AUDIENCE: z.string().min(1).default("orderbol-gateway"),
  STAFF_OWNER_EMAILS: z.string().default(""),
  STAFF_KITCHEN_EMAILS: z.string().default(""),
}).refine((env) => env.DEMO_MODE === "false" || env.TURNSTILE_SITE_KEY !== undefined, {
  path: ["TURNSTILE_SITE_KEY"],
  error: "is needed when DEMO_MODE is true",
});

export type Env = z.infer<typeof envSchema>;

/** Parse the environment. Error messages name keys, never values. */
export function loadEnv(source: Record<string, string | undefined> = process.env): Env {
  const result = envSchema.safeParse(source);
  if (!result.success) {
    const problems = result.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`);
    throw new Error(`invalid web environment:\n  ${problems.join("\n  ")}`);
  }
  return result.data;
}
