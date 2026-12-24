// What the call page shows, derived from the voice service's messages.
import type { Cart, ServerMessage } from "./protocol";

export type Caption = {
  key: string;
  role: "guest" | "assistant";
  turn: number | null;
  text: string;
  interrupted: boolean;
};

export type CallStatus =
  | "idle"
  | "connecting"
  | "notice"
  | "listening"
  | "thinking"
  | "speaking"
  | "ended";

export type CallView = {
  status: CallStatus;
  callId: string | null;
  recording: boolean;
  guestSpeaking: boolean;
  captions: Caption[];
  cart: Cart | null;
  readbackTotalPaise: number | null;
  order: { number: string | null; totalPaise: number | null } | null;
  handoff: string | null;
  contactMasked: string | null;
  ended: { reason: string; outcome: string } | null;
  error: string | null;
};

export type CallAction =
  | { type: "connecting" }
  | { type: "closed"; code: number }
  | { type: "failed"; message: string }
  | { type: "server"; message: ServerMessage };

export const MAX_CAPTIONS = 60;

export const initialView: CallView = {
  status: "idle",
  callId: null,
  recording: false,
  guestSpeaking: false,
  captions: [],
  cart: null,
  readbackTotalPaise: null,
  order: null,
  handoff: null,
  contactMasked: null,
  ended: null,
  error: null,
};

function addCaption(view: CallView, caption: Caption): CallView {
  return { ...view, captions: [...view.captions, caption].slice(-MAX_CAPTIONS) };
}

/** Pipeline B transcribes the guest while the model already answers, so a guest's words
 * can arrive after the reply to them: they go above it. */
function addGuest(view: CallView, caption: Caption): CallView {
  const reply = view.captions.findIndex((c) => c.role === "assistant" && c.turn === caption.turn);
  if (reply < 0) return addCaption(view, caption);
  const captions = [...view.captions.slice(0, reply), caption, ...view.captions.slice(reply)];
  return { ...view, captions: captions.slice(-MAX_CAPTIONS) };
}

export function closeReason(code: number): string {
  if (code === 1013) return "The voice service is busy or not set up. Please try again later.";
  if (code === 4403) return "The pass for this call has expired. Please start again.";
  if (code === 1008) return "This page is not allowed to start a call.";
  return "The call was disconnected.";
}

export function reduce(view: CallView, action: CallAction): CallView {
  switch (action.type) {
    case "connecting":
      return { ...initialView, status: "connecting" };
    case "failed":
      return { ...view, status: "ended", error: action.message };
    case "closed":
      if (view.ended) return { ...view, status: "ended" };
      return { ...view, status: "ended", error: view.error ?? closeReason(action.code) };
    case "server":
      return onMessage(view, action.message);
  }
}

function onMessage(view: CallView, m: ServerMessage): CallView {
  switch (m.type) {
    case "session":
      return { ...view, callId: m.call_id, status: "notice" };
    case "agent_state":
      return view.status === "ended" ? view : { ...view, status: m.state };
    case "audio":
      return addCaption(view, {
        key: `a${m.seq}`,
        role: "assistant",
        turn: m.turn,
        text: m.text,
        interrupted: false,
      });
    case "consent":
      return { ...view, recording: m.recording };
    case "speech":
      return { ...view, guestSpeaking: m.state === "started" };
    case "transcript":
      return addGuest(view, {
        key: `g${m.turn}`,
        role: "guest",
        turn: m.turn,
        text: m.text,
        interrupted: false,
      });
    case "marks":
      if (!m.truncated) return view;
      return {
        ...view,
        captions: view.captions.map((c) =>
          c.role === "assistant" && c.turn === m.turn ? { ...c, interrupted: true } : c,
        ),
      };
    case "readback":
      return { ...view, readbackTotalPaise: m.total_paise };
    case "order_placed":
      return { ...view, order: { number: m.order_number, totalPaise: m.total_paise } };
    case "handoff":
      return { ...view, handoff: m.reason ?? "staff" };
    case "contact_saved":
      return { ...view, contactMasked: m.masked_phone ?? null };
    case "cart_updated":
      return { ...view, cart: m.cart };
    case "error":
      return { ...view, error: m.code === "CALL_FAILED" ? "The call could not start." : view.error };
    case "ended":
      return { ...view, status: "ended", ended: { reason: m.reason, outcome: m.outcome } };
    case "caption":
      return addCaption(view, {
        // one response can have more than one spoken part
        key: `m${m.id}-${view.captions.length}`,
        role: "assistant",
        turn: m.turn,
        text: m.text,
        interrupted: false,
      });
    case "stop_audio":
    case "answer":
      return view;
  }
}

/** "₹252.00" from 25200 paise. */
export function rupees(paise: number): string {
  return `₹${(paise / 100).toFixed(2)}`;
}

/** A table number from the query string (1-999), or null for takeaway. */
export function parseTable(value: string | string[] | undefined): number | null {
  if (typeof value !== "string" || !/^[0-9]{1,3}$/.test(value)) return null;
  const n = Number(value);
  return n >= 1 && n <= 999 ? n : null;
}

export type Pipeline = "A" | "B";

/** `?pipeline=b` picks the realtime voice; anything else is pipeline A. */
export function parsePipeline(value: string | string[] | undefined): Pipeline {
  return typeof value === "string" && value.toLowerCase() === "b" ? "B" : "A";
}

/** The id of a written test script (evals/voice), for calls made to compare pipelines. */
export function parseScript(value: string | string[] | undefined): string | null {
  return typeof value === "string" && /^[A-Za-z0-9-]{1,40}$/.test(value) ? value : null;
}

/** The voice service's WebSocket address for one call. */
export function callUrl(
  base: string,
  call: {
    pipeline: Pipeline;
    table: number | null;
    script: string | null;
    traceparent?: string | null;
    pass?: string | null;
  },
): string {
  const query = new URLSearchParams();
  if (call.table !== null) query.set("table", String(call.table));
  if (call.script !== null) query.set("script", call.script);
  // A browser cannot set headers on a WebSocket: the trace goes in the address.
  if (call.traceparent) query.set("traceparent", call.traceparent);
  // Good for one call within two minutes, so it may be seen in a log afterwards.
  if (call.pass) query.set("pass", call.pass);
  const path = call.pipeline === "B" ? "/ws/realtime" : "/ws/call";
  return `${base}${path}${query.size ? `?${query}` : ""}`;
}
