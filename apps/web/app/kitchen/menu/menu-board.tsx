"use client";

import { useEffect, useMemo, useState } from "react";

import { formatInr } from "@/staff/kitchen-state";

interface MenuItem {
  id: string;
  slug: string;
  name_en: string;
  name_hi: string;
  price_paise: number;
  is_veg: boolean;
  is_jain: boolean;
  available: boolean;
}

interface MenuCategory {
  id: string;
  slug: string;
  name_en: string;
  name_hi: string;
  items: MenuItem[];
}

export function MenuBoard() {
  const [categories, setCategories] = useState<MenuCategory[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [selectedCat, setSelectedCat] = useState<string>("all");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetch("/api/staff/menu", { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Failed to load menu (HTTP ${res.status})`);
        const data = (await res.json()) as { categories: MenuCategory[] };
        if (!active) return;
        setCategories(data.categories);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Could not load menu.");
        setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  // Live availability sync over SSE so two tablets stay aligned immediately.
  useEffect(() => {
    const es = new EventSource("/api/staff/events");
    const onAvail = (event: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(event.data) as {
          payload?: { item_id?: string; available?: boolean };
        };
        const itemId = parsed.payload?.item_id;
        const available = parsed.payload?.available;
        if (!itemId || typeof available !== "boolean") return;
        setCategories((prev) =>
          prev.map((cat) => ({
            ...cat,
            items: cat.items.map((item) => (item.id === itemId ? { ...item, available } : item)),
          })),
        );
      } catch {
        // ignore malformed event
      }
    };
    es.addEventListener("menu.item_availability_changed", onAvail as EventListener);
    return () => es.close();
  }, []);

  const toggleItem = async (item: MenuItem) => {
    setBusyId(item.id);
    setError(null);
    const nextAvailable = !item.available;
    try {
      const res = await fetch(`/api/staff/menu/items/${encodeURIComponent(item.id)}/availability`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ available: nextAvailable }),
      });
      if (!res.ok) {
        setError(`Could not update ${item.name_en} (HTTP ${res.status}).`);
        return;
      }
      const updated = (await res.json()) as MenuItem;
      setCategories((prev) =>
        prev.map((cat) => ({
          ...cat,
          items: cat.items.map((i) => (i.id === updated.id ? { ...i, available: updated.available } : i)),
        })),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Network error.");
    } finally {
      setBusyId(null);
    }
  };

  const soldOutCount = useMemo(
    () => categories.reduce((sum, c) => sum + c.items.filter((i) => !i.available).length, 0),
    [categories],
  );

  const filteredCategories = useMemo(() => {
    const q = search.trim().toLowerCase();
    return categories
      .filter((c) => selectedCat === "all" || c.slug === selectedCat)
      .map((c) => ({
        ...c,
        items: c.items.filter(
          (i) =>
            !q ||
            i.name_en.toLowerCase().includes(q) ||
            i.name_hi.toLowerCase().includes(q) ||
            i.slug.toLowerCase().includes(q),
        ),
      }))
      .filter((c) => c.items.length > 0);
  }, [categories, search, selectedCat]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">Menu Availability (86)</h1>
          <p className="text-sm text-zinc-400">
            Changes take effect immediately in search, the voice agent, and cart validation.
            Currently sold out: <span className="font-bold text-rose-400">{soldOutCount}</span>.
          </p>
        </div>
        <input
          type="search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search dish name…"
          className="min-h-11 w-full rounded-xl border border-zinc-700 bg-zinc-900 px-4 text-sm text-white placeholder:text-zinc-500 sm:w-72"
        />
      </div>

      {error && (
        <div role="alert" className="rounded-xl border border-rose-500/50 bg-rose-950/60 px-4 py-3 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          onClick={() => setSelectedCat("all")}
          className={`min-h-11 rounded-xl px-4 text-sm font-semibold ${
            selectedCat === "all"
              ? "bg-amber-500 text-zinc-950"
              : "border border-zinc-700 bg-zinc-900 text-zinc-300 hover:bg-zinc-800"
          }`}
        >
          All
        </button>
        {categories.map((cat) => (
          <button
            key={cat.id}
            type="button"
            onClick={() => setSelectedCat(cat.slug)}
            className={`min-h-11 rounded-xl px-4 text-sm font-semibold ${
              selectedCat === cat.slug
                ? "bg-amber-500 text-zinc-950"
                : "border border-zinc-700 bg-zinc-900 text-zinc-300 hover:bg-zinc-800"
            }`}
          >
            {cat.name_en}
          </button>
        ))}
      </div>

      {loading ? (
        <p className="py-12 text-center text-zinc-400">Loading menu…</p>
      ) : (
        <div className="space-y-6">
          {filteredCategories.map((cat) => (
            <section key={cat.id} className="space-y-3">
              <h2 className="text-lg font-bold text-zinc-200">
                {cat.name_en}{" "}
                <span className="text-sm font-normal text-zinc-500">{cat.name_hi}</span>
              </h2>
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
                {cat.items.map((item) => {
                  const busy = busyId === item.id;
                  return (
                    <div
                      key={item.id}
                      className={`flex items-center justify-between gap-3 rounded-2xl border p-4 transition ${
                        item.available
                          ? "border-zinc-800 bg-zinc-900"
                          : "border-rose-500/50 bg-rose-950/30"
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span
                            className={`h-2.5 w-2.5 shrink-0 rounded-full ${
                              item.is_veg ? "bg-emerald-500" : "bg-rose-500"
                            }`}
                            title={item.is_veg ? "Veg" : "Non-veg"}
                          />
                          <p className={`truncate text-base font-bold ${item.available ? "text-white" : "text-rose-200 line-through"}`}>
                            {item.name_en}
                          </p>
                        </div>
                        <p className="mt-0.5 truncate text-xs text-zinc-400">
                          {item.name_hi} · {formatInr(item.price_paise)}
                          {item.is_jain ? " · Jain" : ""}
                        </p>
                      </div>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void toggleItem(item)}
                        aria-pressed={!item.available}
                        className={`min-h-12 min-w-28 shrink-0 rounded-xl px-4 text-sm font-bold transition disabled:opacity-50 ${
                          item.available
                            ? "bg-emerald-600 text-white hover:bg-emerald-500"
                            : "bg-rose-600 text-white hover:bg-rose-500"
                        }`}
                      >
                        {busy ? "Saving…" : item.available ? "Available" : "86 / Sold out"}
                      </button>
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
