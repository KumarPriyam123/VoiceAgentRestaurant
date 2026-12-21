// Pure kitchen board state helpers, formatting, and optimistic-concurrency merge logic.
export type OrderStatus = "placed" | "accepted" | "preparing" | "ready" | "completed" | "cancelled";
export type PaymentStatus = "pending" | "paid" | "failed";

export interface StaffOrderOption {
  option_id: string;
  group_key: string;
  slug: string;
  name_en: string;
  name_hi: string;
  price_delta_paise: number;
}

export interface StaffOrderLine {
  item_id: string;
  name_en: string;
  name_hi: string;
  qty: number;
  unit_price_paise: number;
  options: StaffOrderOption[];
  line_total_paise: number;
}

export interface StaffOrder {
  id: string;
  cart_id: string;
  number: string;
  status: OrderStatus;
  payment_status: PaymentStatus;
  channel: "dine_in" | "takeaway";
  table_number: number | null;
  note: string | null;
  lines: StaffOrderLine[];
  totals: {
    subtotal_paise: number;
    packaging_paise: number;
    tax_paise: number;
    tax_rate_bps: number;
    total_paise: number;
  };
  version: number;
  created_at: string;
  updated_at: string;
}

export const BOARD_COLUMNS: readonly Exclude<OrderStatus, "completed" | "cancelled">[] = [
  "placed",
  "accepted",
  "preparing",
  "ready",
];

/** Merge one order into the board map, rejecting any stale version (never overwrite newer state). */
export function upsertOrder(
  current: ReadonlyMap<string, StaffOrder>,
  incoming: StaffOrder,
): Map<string, StaffOrder> {
  const existing = current.get(incoming.id);
  if (existing && incoming.version < existing.version) {
    return new Map(current);
  }
  const next = new Map(current);
  next.set(incoming.id, incoming);
  return next;
}

/** Merge a batch of orders from a resync / initial fetch. */
export function mergeOrders(
  current: ReadonlyMap<string, StaffOrder>,
  incoming: readonly StaffOrder[],
): Map<string, StaffOrder> {
  let next = new Map(current);
  for (const order of incoming) {
    next = upsertOrder(next, order);
  }
  return next;
}

export function nextTransition(
  status: OrderStatus,
): { to: OrderStatus; label: string; style: string } | null {
  switch (status) {
    case "placed":
      return { to: "accepted", label: "Accept Order", style: "bg-sky-600 hover:bg-sky-500 text-white" };
    case "accepted":
      return { to: "preparing", label: "Start Preparing", style: "bg-amber-600 hover:bg-amber-500 text-white" };
    case "preparing":
      return { to: "ready", label: "Mark Ready", style: "bg-emerald-600 hover:bg-emerald-500 text-white" };
    case "ready":
      return { to: "completed", label: "Complete", style: "bg-zinc-200 hover:bg-white text-zinc-950" };
    default:
      return null;
  }
}

export function canCancelOrder(status: OrderStatus): boolean {
  return status === "placed" || status === "accepted";
}

export function formatInr(paise: number): string {
  const negative = paise < 0;
  const abs = Math.abs(paise);
  const rupees = Math.floor(abs / 100);
  const rem = abs % 100;
  const formatted = new Intl.NumberFormat("en-IN").format(rupees);
  const suffix = rem === 0 ? "" : `.${String(rem).padStart(2, "0")}`;
  return `${negative ? "-" : ""}₹${formatted}${suffix}`;
}

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} s`;
  return `${Math.round(ms)} ms`;
}

export function elapsedMinutesLabel(createdIso: string, nowMs: number = Date.now()): string {
  const createdMs = Date.parse(createdIso);
  if (!Number.isFinite(createdMs)) return "—";
  const diffMin = Math.max(0, Math.floor((nowMs - createdMs) / 60_000));
  if (diffMin < 1) return "Just now";
  if (diffMin < 60) return `${diffMin}m`;
  const hrs = Math.floor(diffMin / 60);
  return `${hrs}h ${diffMin % 60}m`;
}
