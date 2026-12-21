"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  BOARD_COLUMNS,
  canCancelOrder,
  elapsedMinutesLabel,
  formatInr,
  mergeOrders,
  nextTransition,
  upsertOrder,
  type OrderStatus,
  type StaffOrder,
} from "@/staff/kitchen-state";

type HelpAlert = { id: number; reason: string; channel: string; tableNumber: number | null };

const COLUMN_META: Record<
  Exclude<OrderStatus, "completed" | "cancelled">,
  { title: string; badge: string }
> = {
  placed: { title: "Placed", badge: "bg-rose-500 text-white" },
  accepted: { title: "Accepted", badge: "bg-sky-500 text-white" },
  preparing: { title: "Preparing", badge: "bg-amber-500 text-zinc-950" },
  ready: { title: "Ready", badge: "bg-emerald-500 text-zinc-950" },
};

export function KitchenBoard() {
  const [ordersMap, setOrdersMap] = useState<ReadonlyMap<string, StaffOrder>>(() => new Map());
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [streamState, setStreamState] = useState<"connecting" | "live" | "reconnecting">("connecting");
  const [notice, setNotice] = useState<{ kind: "info" | "warn" | "error"; text: string } | null>(null);
  const [showArchive, setShowArchive] = useState(false);
  const [helpAlert, setHelpAlert] = useState<HelpAlert | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const lastServerTimeRef = useRef<string | null>(null);
  const hasConnectedOnceRef = useRef(false);

  const fetchOrders = useCallback(async (since?: string | null) => {
    const qs = new URLSearchParams();
    qs.set("today_only", "true");
    if (since) qs.set("since", since);
    const res = await fetch(`/api/staff/orders?${qs.toString()}`, { cache: "no-store" });
    if (!res.ok) {
      throw new Error(`Failed to load orders (HTTP ${res.status})`);
    }
    const data = (await res.json()) as { orders: StaffOrder[]; server_time: string };
    lastServerTimeRef.current = data.server_time;
    setOrdersMap((prev) => mergeOrders(since ? prev : new Map(), data.orders));
    setLoading(false);
  }, []);

  useEffect(() => {
    let active = true;
    fetch("/api/staff/orders?today_only=true", { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Failed to load orders (HTTP ${res.status})`);
        const data = (await res.json()) as { orders: StaffOrder[]; server_time: string };
        if (!active) return;
        lastServerTimeRef.current = data.server_time;
        setOrdersMap(mergeOrders(new Map(), data.orders));
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setNotice({
          kind: "error",
          text: err instanceof Error ? err.message : "Could not load orders.",
        });
        setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  // Refresh elapsed timestamps every 30 s.
  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, []);

  // Live SSE updates with EventSource automatic reconnect (Last-Event-ID) + resync on reconnect.
  useEffect(() => {
    const es = new EventSource("/api/staff/events");
    const onResync = () => {
      void fetchOrders(lastServerTimeRef.current).catch(() => {});
    };
    const onOrderEvent = () => {
      void fetchOrders(lastServerTimeRef.current).catch(() => {});
    };
    const onHelp = (event: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(event.data) as {
          event_id: number;
          payload?: { reason?: string; channel?: string; table_number?: number | null };
        };
        setHelpAlert({
          id: parsed.event_id,
          reason: parsed.payload?.reason ?? "guest_asked",
          channel: parsed.payload?.channel ?? "takeaway",
          tableNumber: parsed.payload?.table_number ?? null,
        });
      } catch {
        // ignore malformed alert
      }
    };

    es.onopen = () => {
      setStreamState("live");
      if (hasConnectedOnceRef.current) {
        // Reconnected after drop: resync any orders updated while disconnected.
        void fetchOrders(lastServerTimeRef.current).catch(() => {});
      }
      hasConnectedOnceRef.current = true;
    };
    es.onerror = () => {
      setStreamState("reconnecting");
    };

    for (const type of [
      "order.placed",
      "order.status_changed",
      "order.paid",
      "order.payment_failed",
    ]) {
      es.addEventListener(type, onOrderEvent);
    }
    es.addEventListener("resync", onResync);
    es.addEventListener("staff.help_requested", onHelp as EventListener);

    return () => {
      es.close();
    };
  }, [fetchOrders]);

  const handleTransition = async (order: StaffOrder, to: OrderStatus) => {
    setBusyId(order.id);
    setNotice(null);
    try {
      const res = await fetch(`/api/staff/orders/${encodeURIComponent(order.id)}/transitions`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ to, expected_version: order.version }),
      });
      if (res.status === 409) {
        // Never overwrite stale state: refetch authoritative orders from core.
        setNotice({
          kind: "warn",
          text: `Order ${order.number} was updated on another screen. Board refreshed.`,
        });
        await fetchOrders(null);
        return;
      }
      if (!res.ok) {
        const errBody = (await res.json().catch(() => null)) as {
          error?: { message?: string };
        } | null;
        setNotice({
          kind: "error",
          text: errBody?.error?.message ?? `Transition failed (HTTP ${res.status}).`,
        });
        return;
      }
      const updated = (await res.json()) as StaffOrder;
      setOrdersMap((prev) => upsertOrder(prev, updated));
    } catch (err) {
      setNotice({
        kind: "error",
        text: err instanceof Error ? err.message : "Network error updating order.",
      });
    } finally {
      setBusyId(null);
    }
  };

  const allOrders = useMemo(() => [...ordersMap.values()], [ordersMap]);
  const byColumn = useMemo(() => {
    const grouped: Record<string, StaffOrder[]> = {
      placed: [],
      accepted: [],
      preparing: [],
      ready: [],
      archive: [],
    };
    for (const order of allOrders) {
      if (order.status === "completed" || order.status === "cancelled") {
        grouped.archive!.push(order);
      } else {
        grouped[order.status]?.push(order);
      }
    }
    for (const key of Object.keys(grouped)) {
      grouped[key]!.sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
    }
    return grouped;
  }, [allOrders]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <h1 className="text-2xl font-bold tracking-tight">Live Kitchen Board</h1>
          <span
            className={`inline-flex items-center gap-2 rounded-full px-3 py-1 text-xs font-semibold ${
              streamState === "live"
                ? "bg-emerald-500/20 text-emerald-400"
                : streamState === "reconnecting"
                  ? "bg-amber-500/20 text-amber-300"
                  : "bg-zinc-700/40 text-zinc-300"
            }`}
          >
            <span
              className={`h-2 w-2 rounded-full ${
                streamState === "live"
                  ? "bg-emerald-400"
                  : streamState === "reconnecting"
                    ? "animate-pulse bg-amber-400"
                    : "bg-zinc-400"
              }`}
            />
            {streamState === "live"
              ? "Live"
              : streamState === "reconnecting"
                ? "Reconnecting..."
                : "Connecting"}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void fetchOrders(null)}
            className="min-h-11 rounded-xl border border-zinc-700 bg-zinc-900 px-4 text-sm font-semibold text-zinc-100 hover:bg-zinc-800"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={() => setShowArchive((v) => !v)}
            className="min-h-11 rounded-xl border border-zinc-700 bg-zinc-900 px-4 text-sm font-semibold text-zinc-100 hover:bg-zinc-800"
          >
            {showArchive ? "Hide" : "Show"} Done ({byColumn.archive!.length})
          </button>
        </div>
      </div>

      {helpAlert && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-rose-500/60 bg-rose-950/80 px-5 py-4 text-rose-100"
        >
          <div className="text-base font-semibold">
            Staff help requested ({helpAlert.reason.replaceAll("_", " ")}) —{" "}
            {helpAlert.channel === "dine_in" && helpAlert.tableNumber
              ? `Table ${helpAlert.tableNumber}`
              : "Takeaway"}
          </div>
          <button
            type="button"
            onClick={() => setHelpAlert(null)}
            className="min-h-11 rounded-xl bg-rose-600 px-4 text-sm font-bold text-white hover:bg-rose-500"
          >
            Dismiss
          </button>
        </div>
      )}

      {notice && (
        <div
          role="status"
          className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-sm font-medium ${
            notice.kind === "warn"
              ? "border-amber-500/50 bg-amber-950/60 text-amber-200"
              : notice.kind === "error"
                ? "border-rose-500/50 bg-rose-950/60 text-rose-200"
                : "border-sky-500/50 bg-sky-950/60 text-sky-200"
          }`}
        >
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} className="text-xs underline">
            Close
          </button>
        </div>
      )}

      {loading ? (
        <p className="py-12 text-center text-lg text-zinc-400">Loading today&apos;s orders…</p>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
          {BOARD_COLUMNS.map((col) => {
            const items = byColumn[col] ?? [];
            const meta = COLUMN_META[col];
            return (
              <section
                key={col}
                aria-label={meta.title}
                className="flex min-h-[60vh] flex-col rounded-2xl border border-zinc-800 bg-zinc-900/70 p-3"
              >
                <div className="mb-3 flex items-center justify-between px-1">
                  <h2 className="text-lg font-bold tracking-tight uppercase">{meta.title}</h2>
                  <span className={`rounded-full px-3 py-1 text-sm font-bold ${meta.badge}`}>
                    {items.length}
                  </span>
                </div>

                <div className="flex flex-1 flex-col gap-3">
                  {items.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-zinc-800 p-6 text-center text-sm text-zinc-500">
                      No orders
                    </div>
                  ) : (
                    items.map((order) => {
                      const next = nextTransition(order.status);
                      const busy = busyId === order.id;
                      return (
                        <article
                          key={order.id}
                          className="rounded-2xl border border-zinc-700/80 bg-zinc-900 p-4 shadow-lg"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <p className="text-xl font-extrabold tracking-tight text-white">
                                {order.number}
                              </p>
                              <p className="mt-0.5 text-sm font-semibold text-amber-400">
                                {order.channel === "dine_in" && order.table_number !== null
                                  ? `Table ${order.table_number}`
                                  : "Takeaway"}
                              </p>
                            </div>
                            <div className="text-right">
                              <span
                                className={`inline-block rounded-lg px-2.5 py-1 text-xs font-bold uppercase ${
                                  order.payment_status === "paid"
                                    ? "bg-emerald-500/20 text-emerald-300"
                                    : order.payment_status === "failed"
                                      ? "bg-rose-500/20 text-rose-300"
                                      : "bg-zinc-700/60 text-zinc-300"
                                }`}
                              >
                                {order.payment_status}
                              </span>
                              <p className="mt-1 text-xs text-zinc-400">
                                {elapsedMinutesLabel(order.created_at, nowMs)}
                              </p>
                            </div>
                          </div>

                          <ul className="mt-3 space-y-2 border-t border-zinc-800 pt-3">
                            {order.lines.map((line, idx) => (
                              <li key={`${line.item_id}-${idx}`} className="text-base leading-snug">
                                <span className="mr-2 font-extrabold text-amber-400">
                                  {line.qty}×
                                </span>
                                <span className="font-semibold text-white">{line.name_en}</span>
                                {line.options.length > 0 && (
                                  <p className="ml-6 text-xs text-zinc-400">
                                    {line.options.map((o) => o.name_en).join(", ")}
                                  </p>
                                )}
                              </li>
                            ))}
                          </ul>

                          {order.note && (
                            <p className="mt-3 rounded-xl border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-sm text-amber-200">
                              Note: {order.note}
                            </p>
                          )}

                          <div className="mt-3 flex items-center justify-between text-sm text-zinc-400">
                            <span>v{order.version}</span>
                            <span className="font-bold text-zinc-200">
                              {formatInr(order.totals.total_paise)}
                            </span>
                          </div>

                          <div className="mt-3 flex flex-col gap-2">
                            {next && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void handleTransition(order, next.to)}
                                className={`min-h-13 w-full rounded-xl px-4 text-base font-bold transition disabled:opacity-50 ${next.style}`}
                              >
                                {busy ? "Updating…" : next.label}
                              </button>
                            )}
                            {canCancelOrder(order.status) && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => {
                                  if (window.confirm(`Cancel order ${order.number}?`)) {
                                    void handleTransition(order, "cancelled");
                                  }
                                }}
                                className="min-h-11 w-full rounded-xl border border-rose-500/40 text-sm font-semibold text-rose-300 transition hover:bg-rose-950/60 disabled:opacity-50"
                              >
                                Cancel
                              </button>
                            )}
                          </div>
                        </article>
                      );
                    })
                  )}
                </div>
              </section>
            );
          })}
        </div>
      )}

      {showArchive && (
        <section className="rounded-2xl border border-zinc-800 bg-zinc-900/70 p-4">
          <h2 className="mb-3 text-lg font-bold">Completed &amp; Cancelled Today</h2>
          {byColumn.archive!.length === 0 ? (
            <p className="text-sm text-zinc-500">None yet today.</p>
          ) : (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {byColumn.archive!.map((order) => (
                <div
                  key={order.id}
                  className="rounded-xl border border-zinc-800 bg-zinc-900 p-3 text-sm"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-bold">{order.number}</span>
                    <span className="rounded bg-zinc-800 px-2 py-0.5 text-xs uppercase text-zinc-300">
                      {order.status}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-zinc-400">
                    {order.lines.map((l) => `${l.qty}× ${l.name_en}`).join(", ")}
                  </p>
                  <p className="mt-1 font-semibold text-zinc-300">
                    {formatInr(order.totals.total_paise)}
                  </p>
                </div>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
