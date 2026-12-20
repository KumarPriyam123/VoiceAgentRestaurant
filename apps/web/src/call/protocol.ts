// Messages from the voice service (docs/voice-protocol.md), checked with zod at the boundary.
import { z } from "zod";

const cartLine = z.object({
  item_id: z.string(),
  name_en: z.string(),
  qty: z.number().int(),
  options: z.array(z.string()),
  line_total_paise: z.number().int(),
});

export const cartSchema = z.object({
  id: z.string(),
  version: z.number().int(),
  lines: z.array(cartLine),
  total_paise: z.number().int(),
});

export const serverMessage = z.discriminatedUnion("type", [
  z.object({
    type: z.literal("session"),
    call_id: z.string(),
    sample_rate: z.number(),
    frame_ms: z.number(),
    max_call_s: z.number(),
  }),
  z.object({
    type: z.literal("agent_state"),
    state: z.enum(["notice", "listening", "thinking", "speaking"]),
  }),
  z.object({
    type: z.literal("audio"),
    seq: z.number().int().nonnegative(),
    turn: z.number().int().nullable(),
    kind: z.enum(["notice", "reply", "readback"]),
    text: z.string(),
    duration_ms: z.number(),
    bytes: z.number().int().nonnegative(),
  }),
  z.object({ type: z.literal("consent"), recording: z.boolean() }),
  z.object({ type: z.literal("speech"), state: z.enum(["started", "ended"]) }),
  z.object({
    type: z.literal("transcript"),
    role: z.literal("guest"),
    turn: z.number().int(),
    text: z.string(),
  }),
  z.object({ type: z.literal("stop_audio"), turn: z.number().int() }),
  z.object({
    type: z.literal("readback"),
    cart_version: z.number().int().nullable(),
    total_paise: z.number().int().nullable(),
  }),
  z.object({
    type: z.literal("order_placed"),
    order_number: z.string().nullable(), // core's number, like "CC-261206-007"
    total_paise: z.number().int().nullable(),
  }),
  z.object({ type: z.literal("handoff"), reason: z.string().nullable() }),
  z.object({ type: z.literal("contact_saved"), masked_phone: z.string().nullable() }),
  z.object({
    type: z.literal("cart_updated"),
    cart: cartSchema.nullable(),
    stage: z.string().nullable(),
  }),
  z.object({
    type: z.literal("marks"),
    turn: z.number().int(),
    marks: z.record(z.string(), z.number()),
    truncated: z.boolean(),
    heard: z.string(),
  }),
  // Pipeline B only: the WebRTC answer, and what the model said.
  z.object({ type: z.literal("answer"), sdp: z.string() }),
  z.object({
    type: z.literal("caption"),
    id: z.string(),
    turn: z.number().int(),
    text: z.string(),
  }),
  z.object({ type: z.literal("error"), code: z.string() }),
  z.object({ type: z.literal("ended"), reason: z.string(), outcome: z.string() }),
]);

export type ServerMessage = z.infer<typeof serverMessage>;
export type AudioHeader = Extract<ServerMessage, { type: "audio" }>;
export type Cart = z.infer<typeof cartSchema>;

/** A server message, or null for anything malformed or unknown. */
export function parseServerMessage(text: string): ServerMessage | null {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  const result = serverMessage.safeParse(data);
  return result.success ? result.data : null;
}

export type ClientMessage =
  | { type: "playback"; seq: number; state: "started" | "done" | "stopped"; played_ms: number }
  | { type: "mute"; muted: boolean }
  | { type: "end" }
  | { type: "offer"; sdp: string }
  | { type: "connected" }
  | { type: "contact"; phone: string; whatsapp_consent: boolean };
