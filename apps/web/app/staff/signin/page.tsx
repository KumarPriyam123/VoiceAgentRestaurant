import type { Metadata } from "next";

import { googleAuthConfigured } from "../../../auth";
import { signInWithGoogle } from "../actions";

export const metadata: Metadata = { title: "Staff Sign In: Chulha & Co." };

type Props = { searchParams: Promise<Record<string, string | string[] | undefined>> };

export default async function StaffSignInPage({ searchParams }: Props) {
  const query = await searchParams;
  const errorParam = typeof query.error === "string" ? query.error : null;

  return (
    <main className="flex min-h-screen items-center justify-center bg-zinc-950 p-6 text-zinc-100">
      <div className="w-full max-w-md rounded-2xl border border-zinc-800 bg-zinc-900 p-8 shadow-2xl">
        <div className="mb-6">
          <p className="text-xs font-semibold tracking-widest text-amber-400 uppercase">
            Chulha &amp; Co.
          </p>
          <h1 className="mt-1 text-2xl font-bold text-white">Staff Console &amp; Kitchen Screen</h1>
          <p className="mt-2 text-sm text-zinc-400">
            Authorized staff only. Sign in with an allowlisted Google account.
          </p>
        </div>

        {errorParam && (
          <div
            role="alert"
            className="mb-5 rounded-xl border border-rose-500/40 bg-rose-950/60 px-4 py-3 text-sm text-rose-200"
          >
            {errorParam === "AccessDenied"
              ? "Your Google account is not on the staff allowlist (or its email is unverified)."
              : "Sign-in could not be completed. Please try again or check your configuration."}
          </div>
        )}

        {googleAuthConfigured ? (
          <form action={signInWithGoogle}>
            <button
              type="submit"
              className="flex min-h-13 w-full items-center justify-center gap-3 rounded-xl bg-white px-5 py-3 text-base font-semibold text-zinc-950 transition hover:bg-zinc-200 active:scale-[0.99]"
            >
              Sign in with Google
            </button>
          </form>
        ) : (
          <div className="rounded-xl border border-amber-500/40 bg-amber-950/40 p-4 text-sm text-amber-100">
            <p className="font-semibold">Google OAuth is not configured yet.</p>
            <p className="mt-1 text-amber-200/80">
              Set <code className="rounded bg-black/30 px-1">GOOGLE_CLIENT_ID</code>,{" "}
              <code className="rounded bg-black/30 px-1">GOOGLE_CLIENT_SECRET</code>, and staff
              email allowlists in <code className="rounded bg-black/30 px-1">.env</code>, then
              restart the web app.
            </p>
          </div>
        )}

        <p className="mt-6 text-center text-xs text-zinc-500">
          Chulha &amp; Co. is a fictional demo restaurant.
        </p>
      </div>
    </main>
  );
}
