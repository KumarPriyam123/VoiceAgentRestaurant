// The public demo (P14): what the guest's browser asks the gateway for, and what the guest
// is told when it says no.
import { z } from "zod";

export type DemoSettings = { gatewayUrl: string; siteKey: string };
export type Refused = { message: string };

const passSchema = z.object({ token: z.string().min(1) });
const refusalSchema = z.object({ error: z.object({ code: z.string() }) });

const TRY_LATER = "This is not working right now. Please try again later.";

const PASS_MESSAGES: Record<string, string> = {
  INVITE_INVALID: "This invite code is not valid, or no longer. Please check it.",
  INVITE_USED_UP: "This invite code has no calls left today. Please come back tomorrow.",
  DEMO_PAUSED:
    "The demo is taking a break: today's budget for calls is used up. Please come back tomorrow.",
  BOT_CHECK_FAILED: "The bot check did not pass. Please try again.",
  TOO_MANY_ATTEMPTS: "Too many attempts. Please wait ten minutes.",
  INVALID_REQUEST: "Please enter the invite code you were given.",
};

const DELETE_MESSAGES: Record<string, string> = {
  CALL_NOT_FOUND:
    "There is no call with this id. It may have been deleted already; if not, please check the id.",
  CALL_NOT_ENDED: "This call has not ended yet. Please try again in a while.",
  INVALID_CALL_ID: "This is not a call id. It looks like 1b4e28ba-2fa1-4d3b-a3f5-ef19b5a7633b.",
  TOO_MANY_ATTEMPTS: "Too many attempts. Please wait an hour.",
};

async function refusal(res: Response, messages: Record<string, string>): Promise<Refused> {
  const body = refusalSchema.safeParse(await res.json().catch(() => null));
  return { message: (body.success && messages[body.data.error.code]) || TRY_LATER };
}

/** A pass for one call, to be used within two minutes. */
export async function requestPass(
  demo: DemoSettings,
  code: string,
  botToken: string,
  fetchImpl: typeof fetch = fetch,
): Promise<{ token: string } | Refused> {
  try {
    const res = await fetchImpl(`${demo.gatewayUrl}/guest/passes`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ code: code.trim(), bot_token: botToken }),
    });
    if (!res.ok) return await refusal(res, PASS_MESSAGES);
    return passSchema.parse(await res.json());
  } catch {
    return { message: TRY_LATER };
  }
}

/** Null once the call is deleted. */
export async function deleteCall(
  gatewayUrl: string,
  callId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<Refused | null> {
  try {
    const res = await fetchImpl(
      `${gatewayUrl}/guest/calls/${encodeURIComponent(callId.trim())}`,
      { method: "DELETE" },
    );
    return res.ok ? null : await refusal(res, DELETE_MESSAGES);
  } catch {
    return { message: TRY_LATER };
  }
}
