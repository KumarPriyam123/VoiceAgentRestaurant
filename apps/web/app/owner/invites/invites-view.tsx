"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { formatInr } from "@/staff/kitchen-state";

interface Invites {
  invites: Array<{
    id: string;
    label: string;
    calls_per_day: number;
    calls_today: number;
    expires_at: string;
    revoked: boolean;
  }>;
  committed_paise_today: number;
  daily_spend_paise: number;
  paused: boolean;
}

const FIELD = "rounded-lg border border-zinc-500 bg-transparent px-3 py-2";

export function InvitesView() {
  const [data, setData] = useState<Invites | null>(null);
  const [created, setCreated] = useState<{ label: string; code: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const res = await fetch("/api/staff/invites", { cache: "no-store" });
    if (!res.ok) throw new Error(`Failed to load invites (HTTP ${res.status})`);
    setData((await res.json()) as Invites);
    setError(null);
  }, []);

  const attempt = useCallback((work: Promise<void>) => {
    work.catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the state is set after a fetch
    attempt(load());
  }, [attempt, load]);

  const create = async (form: HTMLFormElement) => {
    const fields = new FormData(form);
    const label = String(fields.get("label"));
    const res = await fetch("/api/staff/invites", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        label,
        calls_per_day: Number(fields.get("calls_per_day")),
        days: Number(fields.get("days")),
      }),
    });
    if (!res.ok) throw new Error(`Failed to create the invite (HTTP ${res.status})`);
    setCreated({ label, code: ((await res.json()) as { code: string }).code });
    form.reset();
    await load();
  };

  const revoke = async (id: string) => {
    const res = await fetch(`/api/staff/invites/${id}`, { method: "DELETE" });
    if (!res.ok) throw new Error(`Failed to withdraw the invite (HTTP ${res.status})`);
    await load();
  };

  return (
    <section className="mx-auto flex max-w-4xl flex-col gap-6 p-4">
      <h1 className="text-xl font-semibold">Invites</h1>
      {data ? (
        <p>
          Calls today: {formatInr(data.committed_paise_today)} of{" "}
          {formatInr(data.daily_spend_paise)}, including a reserve for calls whose cost is not known
          yet.{data.paused ? " There is no room for another call: the demo is paused." : ""}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-red-500">
          {error}
        </p>
      ) : null}
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event: FormEvent<HTMLFormElement>) => {
          event.preventDefault();
          attempt(create(event.currentTarget));
        }}
      >
        <label className="flex flex-col gap-1 text-sm">
          For whom
          <input name="label" required maxLength={80} className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Calls a day
          <input name="calls_per_day" type="number" min={1} max={100} defaultValue={5} className={FIELD} />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Valid for (days)
          <input name="days" type="number" min={1} max={90} defaultValue={14} className={FIELD} />
        </label>
        <button type="submit" className="min-h-11 rounded-lg bg-amber-500 px-4 font-semibold text-black">
          Create a code
        </button>
      </form>
      {created ? (
        <p role="status" className="rounded-lg border border-amber-500 p-3">
          Code for {created.label}: <b className="font-mono text-lg">{created.code}</b>
          <br />
          Copy it now. It cannot be shown again.
        </p>
      ) : null}
      <div className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead>
            <tr>
              <th className="py-2">For whom</th>
              <th>Calls today</th>
              <th>Valid until</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {data?.invites.map((invite) => {
              const over = new Date(invite.expires_at) < new Date();
              return (
                <tr key={invite.id} className="border-t border-zinc-600">
                  <td className="py-2">{invite.label}</td>
                  <td>
                    {invite.calls_today} of {invite.calls_per_day}
                  </td>
                  <td>{new Date(invite.expires_at).toLocaleDateString("en-IN")}</td>
                  <td className="text-right">
                    {invite.revoked ? (
                      "Withdrawn"
                    ) : over ? (
                      "Expired"
                    ) : (
                      <button
                        type="button"
                        className="min-h-11 px-2 underline"
                        onClick={() => attempt(revoke(invite.id))}
                      >
                        Withdraw
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
