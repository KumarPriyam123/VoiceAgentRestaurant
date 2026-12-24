"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";

import { deleteCall } from "@/call/demo";

/** The call page links here with `#call=<id>`: that part of an address is never sent to a
 * server, so the id does not end up in access logs. */
export function DeleteCall({ gatewayUrl }: { gatewayUrl: string }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    const id = new URLSearchParams(window.location.hash.slice(1)).get("call");
    if (id && input.current) input.current.value = id;
  }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const id = input.current?.value ?? "";
    if (!id.trim()) return;
    setBusy(true);
    setResult(null);
    const refused = await deleteCall(gatewayUrl, id);
    setBusy(false);
    setResult(
      refused ? { ok: false, text: refused.message } : { ok: true, text: "Your call is deleted." },
    );
    if (!refused && input.current) input.current.value = "";
  };

  return (
    <form onSubmit={(e) => void submit(e)} className="flex flex-col gap-3">
      <label className="flex flex-col gap-1 text-sm">
        Call id
        <input
          ref={input}
          name="call"
          autoComplete="off"
          spellCheck={false}
          maxLength={60}
          className="max-w-md rounded-md border border-stone-300 px-3 py-2 font-mono"
        />
      </label>
      <div>
        <button
          type="submit"
          disabled={busy}
          className="rounded-md bg-red-700 px-4 py-2 text-white disabled:opacity-50"
        >
          {busy ? "Deleting…" : "Delete this call"}
        </button>
      </div>
      <p role="status" className={`text-sm ${result?.ok ? "text-green-800" : "text-red-700"}`}>
        {result?.text}
      </p>
    </form>
  );
}
