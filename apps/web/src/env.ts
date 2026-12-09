// Web app server-side settings: the only settings module for this app.
// Every key here must also appear in the repo-root .env.example (drift test).
import { z } from "zod";

export const envSchema = z.object({
  APP_ENV: z.enum(["dev", "test", "prod"]).default("dev"),
  LOG_LEVEL: z.enum(["DEBUG", "INFO", "WARNING", "ERROR"]).default("INFO"),
  GATEWAY_URL: z.url().default("http://127.0.0.1:4000"),
  // The voice service's WebSocket base URL, as the guest's browser reaches it.
  VOICE_WS_URL: z.url({ protocol: /^wss?$/ }).default("ws://127.0.0.1:8004"),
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
