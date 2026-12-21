import type { AddressInfo } from "node:net";

import { SignJWT } from "jose";
import { createClient } from "redis";
import { describe, expect, it } from "vitest";

import {
  InMemoryEventsBus,
  REDIS_EVENTS_CHANNEL,
  RedisEventsBus,
  type OutboxEvent,
} from "../src/events-bus.js";
import { createLogger } from "../src/logger.js";
import { KITCHEN_EMAIL, STAFF_JWT_SECRET, makeTestGateway } from "./fakes.js";

async function kitchenJwt(): Promise<string> {
  const nowSec = Math.floor(Date.now() / 1000);
  return new SignJWT({ email: KITCHEN_EMAIL, role: "kitchen" })
    .setProtectedHeader({ alg: "HS256" })
    .setSubject(KITCHEN_EMAIL)
    .setIssuer("orderbol-web")
    .setAudience("orderbol-gateway")
    .setIssuedAt(nowSec)
    .setExpirationTime(nowSec + 300)
    .sign(new TextEncoder().encode(STAFF_JWT_SECRET));
}

function makeEvent(id: number, type = "order.placed"): OutboxEvent {
  return {
    event_id: id,
    aggregate_type: "order",
    aggregate_id: "11111111-1111-4111-8111-111111111111",
    event_type: type,
    payload: { order_id: "11111111-1111-4111-8111-111111111111", seq: id },
    created_at: "2026-12-21T10:00:00Z",
  };
}

async function readSseIds(
  url: string,
  headers: Record<string, string>,
  stopAfterCount: number,
  onConnected?: () => void,
): Promise<number[]> {
  const controller = new AbortController();
  const res = await fetch(url, { headers, signal: controller.signal });
  if (res.status !== 200 || !res.body) {
    throw new Error(`unexpected SSE status ${String(res.status)}`);
  }
  const reader = (res.body as ReadableStream<Uint8Array>).getReader();
  const decoder = new TextDecoder();
  let buf = "";
  const ids: number[] = [];
  let connectedNotified = false;
  try {
    while (ids.length < stopAfterCount) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buf += decoder.decode(chunk.value, { stream: true });
      if (!connectedNotified && buf.includes(": connected")) {
        connectedNotified = true;
        onConnected?.();
      }
      const chunks = buf.split("\n\n");
      buf = chunks.pop() ?? "";
      for (const chunk of chunks) {
        const idLine = chunk.split("\n").find((l) => l.startsWith("id: "));
        if (idLine) {
          ids.push(Number(idLine.slice(4).trim()));
        }
      }
    }
  } finally {
    controller.abort();
    reader.releaseLock();
  }
  return ids;
}

describe("kitchen SSE stream and reconnect", () => {
  it("replays missed events on Last-Event-ID and dedupes concurrent live events", async () => {
    const bus = new InMemoryEventsBus();
    const { app, core } = makeTestGateway({
      deps: { eventsBus: bus, now: () => new Date() },
    });
    const token = await kitchenJwt();
    const server = app.listen(0, "127.0.0.1");
    await new Promise<void>((resolve) => server.once("listening", resolve));
    const port = (server.address() as AddressInfo).port;
    const url = `http://127.0.0.1:${String(port)}/staff/events`;

    try {
      // Initial connection receives event 1 live, then disconnects.
      core.outboxEvents = [makeEvent(1)];
      const first = await readSseIds(
        url,
        { Authorization: `Bearer ${token}` },
        1,
        () => {
          bus.emit(makeEvent(1));
        },
      );
      expect(first).toEqual([1]);

      // Events 2 and 3 happen while disconnected; event 3 & 4 arrive concurrently during replay!
      core.outboxEvents = [makeEvent(1), makeEvent(2), makeEvent(3)];
      core.onListEvents = async (afterId: number) => {
        bus.emit(makeEvent(3)); // duplicate of replay row 3
        bus.emit(makeEvent(4, "order.status_changed")); // brand new event during replay
        await Promise.resolve();
        const events = core.outboxEvents.filter((e) => e.event_id > afterId);
        return { events, latest_event_id: 3 };
      };

      const reconnected = await readSseIds(
        url,
        { Authorization: `Bearer ${token}`, "Last-Event-ID": "1" },
        3,
      );
      // Exactly 2, 3, 4 — no missing event and no duplicate event 3!
      expect(reconnected).toEqual([2, 3, 4]);
    } finally {
      await new Promise<void>((resolve) => {
        server.close(() => {
          resolve();
        });
      });
      await bus.close();
    }
  });

  it("streams real Redis pub/sub messages through RedisEventsBus", async () => {
    const redisUrl = process.env.REDIS_URL ?? "redis://127.0.0.1:46379/0";
    const probe = createClient({ url: redisUrl });
    try {
      await probe.connect();
    } catch {
      if (process.env.REQUIRE_PG === "1") {
        throw new Error(`Redis unreachable at ${redisUrl} with REQUIRE_PG=1`);
      }
      return;
    }

    const bus = new RedisEventsBus(redisUrl, createLogger("ERROR"));
    try {
      await bus.start();
      const received = new Promise<OutboxEvent>((resolve) => {
        bus.subscribe((event) => {
          if (event.event_id === 999) resolve(event);
        });
      });
      await probe.publish(REDIS_EVENTS_CHANNEL, JSON.stringify(makeEvent(999, "order.paid")));
      const event = await received;
      expect(event.event_type).toBe("order.paid");
      expect(event.event_id).toBe(999);
    } finally {
      await bus.close();
      await probe.quit();
    }
  });
});
