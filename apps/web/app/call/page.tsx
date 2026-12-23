import type { Metadata } from "next";

import { parsePipeline, parseScript, parseTable } from "@/call/state";
import { loadEnv } from "@/env";
import { currentTraceparent } from "@/trace-context";

import { CallPanel } from "./call-panel";

export const metadata: Metadata = { title: "Order by voice: Chulha & Co." };

type Props = { searchParams: Promise<Record<string, string | string[] | undefined>> };

export default async function CallPage({ searchParams }: Props) {
  const query = await searchParams;
  const table = parseTable(query.table);
  const env = loadEnv();
  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col gap-6 p-6">
      <header className="flex items-baseline justify-between gap-4">
        <h1 className="text-2xl font-semibold">Chulha &amp; Co.</h1>
        <span className="text-sm text-stone-500">
          {table === null ? "Takeaway" : `Table ${table}`}
        </span>
      </header>
      <CallPanel
        wsUrl={env.VOICE_WS_URL}
        table={table}
        pipeline={parsePipeline(query.pipeline)}
        script={parseScript(query.script)}
        traceparent={currentTraceparent()}
      />
      <p className="text-xs text-stone-500">Chulha &amp; Co. is a fictional demo restaurant.</p>
    </main>
  );
}
