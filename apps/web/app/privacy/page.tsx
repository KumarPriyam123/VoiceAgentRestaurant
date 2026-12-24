import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";

import { loadEnv } from "@/env";

import { DeleteCall } from "./delete-call";

export const metadata: Metadata = { title: "Privacy: Chulha & Co." };
// The contact address and the retention period come from the running server's settings.
export const dynamic = "force-dynamic";

export default function PrivacyPage() {
  const env = loadEnv();
  const days = env.RETENTION_DAYS;
  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col gap-6 p-6">
      <header className="flex flex-col gap-2">
        <h1 className="text-2xl font-semibold">Your data</h1>
        <p className="text-stone-600">
          Chulha &amp; Co. is a fictional restaurant: this site demonstrates ordering by voice. No
          food is cooked and no real money is taken. Your voice, however, is real, so here is what
          happens to it.
        </p>
      </header>

      <Section title="What is kept">
        <ul className="list-disc pl-5">
          <li>
            <b>Your call.</b> After the notice at the start has played: a sound recording of both
            sides, the text of what was said, a short summary, and technical figures such as
            answer times and cost. With the second voice (pipeline B) the text is kept, but not
            the sound. If you hang up during the notice, neither sound nor text is kept.
          </li>
          <li>
            <b>Your order.</b> Dishes, prices, table number and notes you gave with it.
          </li>
          <li>
            <b>Your WhatsApp number</b>, only if you enter it, or say yes on the phone to
            messages to the number you call from. It is stored encrypted.
          </li>
          <li>
            <b>Your internet address</b>, for an hour at most, to limit how often someone can try
            an invite code.
          </li>
        </ul>
      </Section>

      <Section title="For how long">
        <p>
          {days} days. Then the call, its recording and text, your number and your notes are
          deleted automatically. The order remains as a sale without anything that says whose it
          was, and what the call cost remains in that day&apos;s sum. Database backups are overwritten within another 7 days.
        </p>
      </Section>

      <Section title="Who else handles it">
        <p>
          To understand and answer you, sound and text are sent to the companies whose models this
          demo uses: Sarvam AI and ElevenLabs for speech, OpenAI and Anthropic for language, as the
          demo is set up. WhatsApp messages go through Meta, test payment links through Razorpay,
          and the bot check on the call page is Cloudflare&apos;s. Never say or type card or bank
          details here: nobody will ask for them.
        </p>
      </Section>

      <Section title="Delete my call">
        <p>
          The call page shows your call id when the call is over. With it you can delete the call
          now: recording, text, summary, and the number and notes on your order. This cannot be
          undone. Messages that have already reached WhatsApp stay there. If you ordered by
          phone you have no call id: ask us, with the day and time of your call.
        </p>
        <DeleteCall gatewayUrl={env.PUBLIC_GATEWAY_URL} />
      </Section>

      <Section title="Questions">
        <p>
          {env.PRIVACY_CONTACT_EMAIL ? (
            <>
              Write to{" "}
              <a className="underline" href={`mailto:${env.PRIVACY_CONTACT_EMAIL}`}>
                {env.PRIVACY_CONTACT_EMAIL}
              </a>{" "}
              to ask what is stored about you, to have it corrected or deleted, or to complain.
            </>
          ) : (
            "Ask the person who gave you the invite code."
          )}
        </p>
      </Section>

      <p className="text-sm">
        <Link className="underline" href="/call">
          Back to the call page
        </Link>
      </p>
    </main>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-lg font-medium">{title}</h2>
      {children}
    </section>
  );
}
