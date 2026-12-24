import path from "node:path";

import { createApp } from "./app.js";
import { EnvError, loadEnv } from "./env.js";
import { RedisEventsBus } from "./events-bus.js";
import { createLogger } from "./logger.js";
import { RedisRateLimiter } from "./rate-limit.js";
import { configureTracing } from "./tracing.js";

const PORT = 4000;

async function main(): Promise<void> {
  let env;
  try {
    env = loadEnv();
  } catch (err) {
    if (err instanceof EnvError) {
      process.stderr.write(`${err.message}\n`);
      process.exit(1);
    }
    throw err;
  }
  const logger = createLogger(env.LOG_LEVEL);
  const tracing = configureTracing(env);
  const eventsBus = new RedisEventsBus(env.REDIS_URL, logger);
  try {
    await eventsBus.start();
    logger.info("connected redis events subscriber");
  } catch (err) {
    logger.warn(
      { err: err instanceof Error ? err.message : String(err) },
      "redis events subscriber failed to connect at startup; live SSE updates unavailable until reconnect",
    );
  }
  const limiter = new RedisRateLimiter(env.REDIS_URL, logger);
  limiter.start().catch((err: unknown) => {
    logger.warn(
      { err: err instanceof Error ? err.message : String(err) },
      "rate limiter not connected: guest routes refuse until it is",
    );
  });
  const evalsDir = path.isAbsolute(env.EVALS_RESULTS_DIR)
    ? env.EVALS_RESULTS_DIR
    : path.resolve(process.cwd(), "../..", env.EVALS_RESULTS_DIR);
  const server = createApp(env, logger, { eventsBus, evalsDir, limiter }).listen(PORT, () => {
    logger.info({ port: PORT }, "gateway listening");
  });

  const shutdown = (signal: string): void => {
    logger.info({ signal }, "shutting down");
    server.close(() => {
      void Promise.allSettled([eventsBus.close(), limiter.close(), tracing?.shutdown()]).finally(() =>
        process.exit(0),
      );
    });
    setTimeout(() => process.exit(1), 10_000).unref();
  };
  process.on("SIGTERM", () => {
    shutdown("SIGTERM");
  });
  process.on("SIGINT", () => {
    shutdown("SIGINT");
  });
}

void main();
