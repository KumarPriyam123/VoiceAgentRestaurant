// Outbox event fan-out for kitchen SSE (Redis pub/sub subscribed once at process level).
import { createClient } from "redis";
import type { Logger } from "pino";
import { z } from "zod";

export const REDIS_EVENTS_CHANNEL = "orderbol:events";

export const outboxEventSchema = z.object({
  event_id: z.number().int().positive(),
  aggregate_type: z.string().min(1),
  aggregate_id: z.string().min(1),
  event_type: z.string().min(1),
  payload: z.record(z.string(), z.unknown()),
  created_at: z.string().min(1),
});

export type OutboxEvent = z.infer<typeof outboxEventSchema>;
export type EventListener = (event: OutboxEvent) => void;

export interface EventsBus {
  subscribe(listener: EventListener): () => void;
  close(): Promise<void>;
}

export class InMemoryEventsBus implements EventsBus {
  private readonly listeners = new Set<EventListener>();

  subscribe(listener: EventListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  emit(event: OutboxEvent): void {
    for (const listener of this.listeners) {
      listener(event);
    }
  }

  close(): Promise<void> {
    this.listeners.clear();
    return Promise.resolve();
  }
}

export class RedisEventsBus implements EventsBus {
  private readonly listeners = new Set<EventListener>();
  private readonly client: ReturnType<typeof createClient>;
  private started = false;
  private closed = false;

  constructor(
    redisUrl: string,
    private readonly logger: Logger,
    private readonly channel: string = REDIS_EVENTS_CHANNEL,
  ) {
    this.client = createClient({ url: redisUrl });
    this.client.on("error", (err: unknown) => {
      this.logger.warn(
        { err: err instanceof Error ? err.message : String(err) },
        "redis events subscriber error",
      );
    });
  }

  async start(): Promise<void> {
    if (this.started || this.closed) return;
    this.started = true;
    await this.client.connect();
    await this.client.subscribe(this.channel, (rawMessage) => {
      let json: unknown;
      try {
        json = JSON.parse(rawMessage);
      } catch {
        this.logger.warn({ channel: this.channel }, "dropped non-JSON redis event");
        return;
      }
      const parsed = outboxEventSchema.safeParse(json);
      if (!parsed.success) {
        this.logger.warn({ channel: this.channel }, "dropped invalid redis event envelope");
        return;
      }
      for (const listener of this.listeners) {
        listener(parsed.data);
      }
    });
  }

  subscribe(listener: EventListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  async close(): Promise<void> {
    this.closed = true;
    this.listeners.clear();
    if (this.client.isOpen) {
      await this.client.quit();
    }
  }
}
