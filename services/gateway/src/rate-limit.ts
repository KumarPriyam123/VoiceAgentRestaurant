// How often one guest may try something (P14). Counted in Redis, so that it holds for any
// number of gateway tasks and across restarts.
import type { Logger } from "pino";
import { createClient } from "redis";

export interface RateLimiter {
  /** Counts one attempt; false once there were more than `limit` within `windowS` seconds. */
  allow(key: string, limit: number, windowS: number): Promise<boolean>;
  close(): Promise<void>;
}

/** For tests and for a gateway that runs without Redis: counts in this process only. */
export class InMemoryRateLimiter implements RateLimiter {
  private readonly windows = new Map<string, { count: number; endsAt: number }>();

  constructor(private readonly now: () => Date = () => new Date()) {}

  allow(key: string, limit: number, windowS: number): Promise<boolean> {
    const at = this.now().getTime();
    let window = this.windows.get(key);
    if (!window || window.endsAt <= at) {
      window = { count: 0, endsAt: at + windowS * 1000 };
      this.windows.set(key, window);
    }
    window.count += 1;
    return Promise.resolve(window.count <= limit);
  }

  close(): Promise<void> {
    this.windows.clear();
    return Promise.resolve();
  }
}

export class RedisRateLimiter implements RateLimiter {
  private readonly client: ReturnType<typeof createClient>;

  constructor(redisUrl: string, logger: Logger) {
    // Without Redis an attempt fails at once instead of waiting for it to come back.
    this.client = createClient({ url: redisUrl, disableOfflineQueue: true });
    this.client.on("error", (err: unknown) => {
      logger.warn({ err: err instanceof Error ? err.message : String(err) }, "rate limiter error");
    });
  }

  async start(): Promise<void> {
    await this.client.connect();
  }

  async allow(key: string, limit: number, windowS: number): Promise<boolean> {
    const name = `ratelimit:${key}`;
    // The first attempt starts the window. Both commands run together, so a counter
    // without an end cannot be left behind.
    const replies = await this.client
      .multi()
      .set(name, 0, { expiration: { type: "EX", value: windowS }, condition: "NX" })
      .incr(name)
      .exec();
    return Number(replies[1]) <= limit;
  }

  async close(): Promise<void> {
    if (this.client.isReady) await this.client.close();
    else if (this.client.isOpen) this.client.destroy();
  }
}

/** The guest an address stands for: one IPv4 address, or an IPv6 network of 64 bits, which
 * is what a home or a phone gets (with single addresses, one guest would have 2^64). */
export function guestOf(ip: string | undefined): string {
  if (!ip) return "unknown";
  const v4 = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/i.exec(ip)?.[1];
  if (v4) return v4;
  if (!ip.includes(":")) return ip;
  const [head = "", tail] = ip.toLowerCase().replace(/%.*$/, "").split("::");
  const left = head ? head.split(":") : [];
  const right = tail ? tail.split(":") : [];
  const zeros = tail === undefined ? 0 : Math.max(0, 8 - left.length - right.length);
  const groups = [...left, ...Array<string>(zeros).fill("0"), ...right];
  return `${groups
    .slice(0, 4)
    .map((g) => g.replace(/^0+(?=.)/, ""))
    .join(":")}::/64`;
}
