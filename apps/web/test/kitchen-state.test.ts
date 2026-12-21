import { describe, expect, it } from "vitest";

import {
  canCancelOrder,
  formatInr,
  formatMs,
  mergeOrders,
  nextTransition,
  upsertOrder,
  type StaffOrder,
} from "../src/staff/kitchen-state";

function makeOrder(overrides: Partial<StaffOrder> = {}): StaffOrder {
  return {
    id: "ord-1",
    cart_id: "cart-1",
    number: "CC-261221-001",
    status: "placed",
    payment_status: "pending",
    channel: "dine_in",
    table_number: 3,
    note: null,
    lines: [],
    totals: {
      subtotal_paise: 42000,
      packaging_paise: 0,
      tax_paise: 2100,
      tax_rate_bps: 500,
      total_paise: 44100,
    },
    version: 1,
    created_at: "2026-12-21T10:00:00Z",
    updated_at: "2026-12-21T10:00:00Z",
    ...overrides,
  };
}

describe("kitchen board state and two-tab consistency", () => {
  it("never lets a stale order overwrite a newer version", () => {
    const initial = new Map<string, StaffOrder>([["ord-1", makeOrder({ status: "accepted", version: 2 })]]);
    const stale = makeOrder({ status: "placed", version: 1 });
    const afterStale = upsertOrder(initial, stale);
    expect(afterStale.get("ord-1")?.status).toBe("accepted");
    expect(afterStale.get("ord-1")?.version).toBe(2);

    const newer = makeOrder({ status: "preparing", version: 3 });
    const afterNewer = upsertOrder(afterStale, newer);
    expect(afterNewer.get("ord-1")?.status).toBe("preparing");
    expect(afterNewer.get("ord-1")?.version).toBe(3);
  });

  it("keeps two tabs consistent when tab B submits a stale transition and refetches", () => {
    // Shared authoritative store representing core Postgres optimistic locking.
    let dbOrder = makeOrder({ status: "placed", version: 1 });
    const transitionDb = (to: StaffOrder["status"], expectedVersion: number) => {
      if (dbOrder.version !== expectedVersion) {
        return { ok: false as const, status: 409 as const };
      }
      dbOrder = { ...dbOrder, status: to, version: dbOrder.version + 1 };
      return { ok: true as const, order: dbOrder };
    };

    let tabA = mergeOrders(new Map(), [dbOrder]);
    let tabB = mergeOrders(new Map(), [dbOrder]);

    // Tab A rapidly accepts v1 -> v2.
    const a1 = transitionDb("accepted", tabA.get("ord-1")!.version);
    expect(a1.ok).toBe(true);
    if (a1.ok) tabA = upsertOrder(tabA, a1.order);

    // Tab B still holds stale v1 and tries to accept -> 409 rejected, triggers refetch.
    const b1 = transitionDb("accepted", tabB.get("ord-1")!.version);
    expect(b1).toEqual({ ok: false, status: 409 });
    // Refetch syncs Tab B with authoritative DB state (v2 accepted).
    tabB = mergeOrders(tabB, [dbOrder]);
    expect(tabB.get("ord-1")).toEqual(tabA.get("ord-1"));

    // Tab A advances v2 -> v3 preparing; even if Tab A receives a delayed v2 replay it stays at v3.
    const a2 = transitionDb("preparing", tabA.get("ord-1")!.version);
    expect(a2.ok).toBe(true);
    if (a2.ok) tabA = upsertOrder(tabA, a2.order);
    tabA = upsertOrder(tabA, makeOrder({ status: "accepted", version: 2 }));
    expect(tabA.get("ord-1")?.status).toBe("preparing");
    expect(tabA.get("ord-1")?.version).toBe(3);
  });

  it("maps allowed lifecycle actions and formats INR/ms cleanly", () => {
    expect(nextTransition("placed")?.to).toBe("accepted");
    expect(nextTransition("accepted")?.to).toBe("preparing");
    expect(nextTransition("preparing")?.to).toBe("ready");
    expect(nextTransition("ready")?.to).toBe("completed");
    expect(nextTransition("completed")).toBeNull();
    expect(nextTransition("cancelled")).toBeNull();
    expect(canCancelOrder("placed")).toBe(true);
    expect(canCancelOrder("accepted")).toBe(true);
    expect(canCancelOrder("preparing")).toBe(false);
    expect(formatInr(12345650)).toBe("₹1,23,456.50");
    expect(formatInr(44100)).toBe("₹441");
    expect(formatMs(320)).toBe("320 ms");
    expect(formatMs(1450)).toBe("1.45 s");
    expect(formatMs(null)).toBe("—");
  });
});
