// Gateway settings: the only settings module for this service.
// Every key here must also appear in the repo-root .env.example (drift test).
import { z } from "zod";

export const envSchema = z.object({
  APP_ENV: z.enum(["dev", "test", "prod"]).default("dev"),
  LOG_LEVEL: z.enum(["DEBUG", "INFO", "WARNING", "ERROR"]).default("INFO"),
  CORE_URL: z.url().default("http://127.0.0.1:8001"),
  // This service's token when calling core (INTERNAL_TOKEN_<CALLER>).
  INTERNAL_TOKEN_GATEWAY: z.string().min(32),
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
