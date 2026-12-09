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
  order: { number: number | null; totalPaise: number | null } | null;
  handoff: string | null;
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
  ended: null,
  error: null,
};

function addCaption(view: CallView, caption: Caption): CallView {
  return { ...view, captions: [...view.captions, caption].slice(-MAX_CAPTIONS) };
}

export function closeReason(code: number): string {
  if (code === 1013) return "The voice service is busy or not set up. Please try again later.";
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
      return addCaption(view, {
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
    case "cart_updated":
      return { ...view, cart: m.cart };
    case "error":
      return { ...view, error: m.code === "CALL_FAILED" ? "The call could not start." : view.error };
    case "ended":
      return { ...view, status: "ended", ended: { reason: m.reason, outcome: m.outcome } };
    case "stop_audio":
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
