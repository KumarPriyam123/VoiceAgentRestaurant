// Cloudflare Turnstile: is the browser that asks for a call used by a person? (P14)
// Docs: https://developers.cloudflare.com/turnstile/get-started/server-side-validation/
// A token is good for five minutes and one use. The widget is tied to the site's host name
// in Cloudflare's dashboard. The guest's address is optional there and is not sent.
import { z } from "zod";

const SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify";
const TIMEOUT_MS = 5000;
const answerSchema = z.object({ success: z.boolean() });

export interface BotCheck {
  /** False: not a person, or an old token. Throws if Cloudflare cannot be reached. */
  passed(token: string): Promise<boolean>;
}

export class TurnstileCheck implements BotCheck {
  constructor(
    private readonly secret: string,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {}

  async passed(token: string): Promise<boolean> {
    const res = await this.fetchImpl(SITEVERIFY, {
      method: "POST",
      body: new URLSearchParams({ secret: this.secret, response: token }),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    // A refused token is also answered with JSON; anything else is an outage.
    return answerSchema.parse(await res.json()).success;
  }
}
