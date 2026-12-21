import Link from "next/link";

import { signOutStaff } from "./actions";

export function StaffForbidden({ email, role }: { email: string; role: string | null }) {
  return (
    <main className="flex min-h-screen items-center justify-center bg-zinc-950 p-6 text-zinc-100">
      <div className="w-full max-w-md rounded-2xl border border-zinc-800 bg-zinc-900 p-8">
        <h1 className="text-xl font-bold text-white">Access restricted</h1>
        <p className="mt-2 text-sm text-zinc-300">
          Signed in as <span className="font-medium text-white">{email}</span>
          {role ? ` (${role})` : ""}. This page requires the <span className="font-semibold">owner</span> role.
        </p>
        <div className="mt-6 flex flex-wrap gap-3">
          <Link
            href="/kitchen"
            className="inline-flex min-h-11 items-center rounded-xl bg-amber-500 px-4 py-2 text-sm font-semibold text-zinc-950 hover:bg-amber-400"
          >
            Back to Kitchen Board
          </Link>
          <form action={signOutStaff}>
            <button
              type="submit"
              className="inline-flex min-h-11 items-center rounded-xl border border-zinc-700 px-4 py-2 text-sm font-medium text-zinc-200 hover:bg-zinc-800"
            >
              Sign out
            </button>
          </form>
        </div>
      </div>
    </main>
  );
}
