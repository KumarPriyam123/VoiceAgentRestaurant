"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useSyncExternalStore, type ReactNode } from "react";

import type { StaffRole } from "@/staff/auth-config";

import { signOutStaff } from "./actions";

const THEME_KEY = "orderbol-staff-theme";
const THEME_EVENT = "orderbol-theme-change";

function subscribeTheme(onChange: () => void): () => void {
  window.addEventListener("storage", onChange);
  window.addEventListener(THEME_EVENT, onChange);
  return () => {
    window.removeEventListener("storage", onChange);
    window.removeEventListener(THEME_EVENT, onChange);
  };
}

function readDarkSnapshot(): boolean {
  try {
    return window.localStorage.getItem(THEME_KEY) !== "light";
  } catch {
    return true;
  }
}

export function StaffShell({
  email,
  role,
  children,
}: {
  email: string;
  role: StaffRole;
  children: ReactNode;
}) {
  const pathname = usePathname();
  // Kitchen-tablet friendly: dark mode by default (hydration-safe via useSyncExternalStore).
  const dark = useSyncExternalStore(subscribeTheme, readDarkSnapshot, () => true);

  const toggleTheme = () => {
    const next = !dark;
    try {
      window.localStorage.setItem(THEME_KEY, next ? "dark" : "light");
    } catch {
      // ignore storage errors
    }
    window.dispatchEvent(new Event(THEME_EVENT));
  };

  const navItems: Array<{ href: string; label: string; ownerOnly?: boolean }> = [
    { href: "/kitchen", label: "Kitchen" },
    { href: "/kitchen/menu", label: "Menu (86)" },
    { href: "/owner", label: "Dashboard", ownerOnly: true },
    { href: "/owner/calls", label: "Calls", ownerOnly: true },
    { href: "/owner/invites", label: "Invites", ownerOnly: true },
  ];

  const surface = dark
    ? "min-h-screen bg-zinc-950 text-zinc-100"
    : "min-h-screen bg-stone-100 text-stone-900";
  const bar = dark
    ? "border-b border-zinc-800 bg-zinc-900/95"
    : "border-b border-stone-300 bg-white/95";

  return (
    <div className={surface} data-theme={dark ? "dark" : "light"}>
      <header className={`sticky top-0 z-20 backdrop-blur ${bar}`}>
        <div className="mx-auto flex max-w-[1600px] flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2 sm:gap-4">
            <Link href="/kitchen" className="text-lg font-bold tracking-tight whitespace-nowrap">
              <span className="text-amber-500">OrderBol</span>{" "}
              <span className={dark ? "text-zinc-300" : "text-stone-600"}>Chulha &amp; Co.</span>
            </Link>
            <nav className="flex flex-wrap items-center gap-1.5" aria-label="Staff navigation">
              {navItems
                .filter((item) => !item.ownerOnly || role === "owner")
                .map((item) => {
                  const active =
                    item.href === "/kitchen"
                      ? pathname === "/kitchen"
                      : item.href === "/owner"
                        ? pathname === "/owner"
                        : pathname.startsWith(item.href);
                  return (
                    <Link
                      key={item.href}
                      href={item.href}
                      className={`inline-flex min-h-11 items-center rounded-xl px-4 text-sm font-semibold transition ${
                        active
                          ? "bg-amber-500 text-zinc-950"
                          : dark
                            ? "text-zinc-300 hover:bg-zinc-800 hover:text-white"
                            : "text-stone-700 hover:bg-stone-200"
                      }`}
                    >
                      {item.label}
                    </Link>
                  );
                })}
            </nav>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={toggleTheme}
              className={`min-h-11 rounded-xl border px-3.5 text-sm font-medium transition ${
                dark
                  ? "border-zinc-700 text-zinc-200 hover:bg-zinc-800"
                  : "border-stone-300 text-stone-700 hover:bg-stone-200"
              }`}
              aria-label="Toggle dark or light theme"
            >
              {dark ? "Light mode" : "Dark mode"}
            </button>
            <span
              className={`hidden rounded-full px-3 py-1 text-xs font-semibold uppercase sm:inline-block ${
                role === "owner"
                  ? "bg-emerald-500/20 text-emerald-400"
                  : "bg-sky-500/20 text-sky-400"
              }`}
            >
              {role}
            </span>
            <span className={`hidden max-w-44 truncate text-xs md:inline ${dark ? "text-zinc-400" : "text-stone-500"}`}>
              {email}
            </span>
            <form action={signOutStaff}>
              <button
                type="submit"
                className={`min-h-11 rounded-xl border px-3.5 text-sm font-medium transition ${
                  dark
                    ? "border-zinc-700 text-zinc-200 hover:bg-zinc-800"
                    : "border-stone-300 text-stone-700 hover:bg-stone-200"
                }`}
              >
                Sign out
              </button>
            </form>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-[1600px] p-4 sm:p-5">{children}</main>
    </div>
  );
}
