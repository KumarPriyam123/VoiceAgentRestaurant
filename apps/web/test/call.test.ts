import { describe, expect, it } from "vitest";

import { parseServerMessage } from "../src/call/protocol";
import {
  callUrl,
  initialView,
  parsePipeline,
  parseScript,
  parseTable,
  reduce,
  rupees,
  type CallView,
} from "../src/call/state";

function apply(view: CallView, ...messages: object[]): CallView {
  return messages.reduce<CallView>((v, m) => {
    const message = parseServerMessage(JSON.stringify(m));
    if (!message) throw new Error(`rejected: ${JSON.stringify(m)}`);
    return reduce(v, { type: "server", message });
  }, view);
}

describe("call messages", () => {
  it("rejects malformed or unknown messages", () => {
    expect(parseServerMessage("not json")).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "surprise" }))).toBeNull();
    expect(parseServerMessage(JSON.stringify({ type: "audio", seq: -1 }))).toBeNull();
  });

  it("builds captions, the cart and the order from a call", () => {
    const view = apply(
      initialView,
      { type: "session", call_id: "c1", sample_rate: 16000, frame_ms: 20, max_call_s: 480 },
      { type: "consent", recording: true },
      { type: "transcript", role: "guest", turn: 1, text: "do butter naan" },
      { type: "audio", seq: 2, turn: 1, kind: "reply", text: "Do butter naan.", duration_ms: 900, bytes: 28800 },
      {
        type: "cart_updated",
        stage: "ordering",
        cart: {
          id: "k1",
          version: 2,
          total_paise: 25200,
          lines: [{ item_id: "i1", name_en: "Butter Naan", qty: 2, options: [], line_total_paise: 12000 }],
        },
      },
      { type: "marks", turn: 1, marks: { speech_end: 10 }, truncated: true, heard: "Do" },
      { type: "order_placed", order_number: "CC-261206-012", total_paise: 25200 },
    );
    expect(view.callId).toBe("c1");
    expect(view.recording).toBe(true);
    expect(view.captions.map((c) => [c.role, c.text, c.interrupted])).toEqual([
      ["guest", "do butter naan", false],
      ["assistant", "Do butter naan.", true],
    ]);
    expect(view.cart?.lines[0]?.qty).toBe(2);
    expect(view.order).toEqual({ number: "CC-261206-012", totalPaise: 25200 });
  });

  it("shows the model's words, with a late guest transcript above the reply to it", () => {
    const view = apply(
      initialView,
      { type: "caption", id: "r0", turn: 0, text: "Namaste!" },
      { type: "caption", id: "r1", turn: 1, text: "Ek paneer tikka." },
      { type: "caption", id: "r1", turn: 1, text: "Aur kuch?" },
      { type: "transcript", role: "guest", turn: 1, text: "ek paneer tikka" },
      { type: "answer", sdp: "v=0" },
      { type: "marks", turn: 1, marks: { speech_end: 10 }, truncated: true, heard: "" },
    );
    expect(view.captions.map((c) => [c.role, c.text, c.interrupted])).toEqual([
      ["assistant", "Namaste!", false],
      ["guest", "ek paneer tikka", false],
      ["assistant", "Ek paneer tikka.", true],
      ["assistant", "Aur kuch?", true],
    ]);
    expect(new Set(view.captions.map((c) => c.key)).size).toBe(4);
  });

  it("plays and captions the read-back of pipeline B", () => {
    const readback = { type: "audio", seq: 3, turn: 2, kind: "readback", text: "Aapka order…", duration_ms: 900, bytes: 28800 };
    expect(apply(initialView, readback).captions).toHaveLength(1);
  });

  it("explains why a call closed", () => {
    const view = reduce({ ...initialView, status: "listening" }, { type: "closed", code: 1013 });
    expect(view.status).toBe("ended");
    expect(view.error).toMatch(/busy/);
  });

  it("keeps a bounded caption list", () => {
    const transcripts = Array.from({ length: 100 }, (_, i) => ({
      type: "transcript",
      role: "guest",
      turn: i,
      text: `t${i}`,
    }));
    expect(apply(initialView, ...transcripts).captions).toHaveLength(60);
  });
});

describe("helpers", () => {
  it("formats paise and reads the table number", () => {
    expect(rupees(25200)).toBe("₹252.00");
    expect(parseTable("7")).toBe(7);
    expect(parseTable("0")).toBeNull();
    expect(parseTable("12a")).toBeNull();
    expect(parseTable(["3"])).toBeNull();
    expect(parseTable(undefined)).toBeNull();
  });
});

describe("which call the page makes", () => {
  it("uses pipeline A unless the address asks for B", () => {
    expect(parsePipeline(undefined)).toBe("A");
    expect(parsePipeline("c")).toBe("A");
    expect(parsePipeline(["b"])).toBe("A");
    expect(parsePipeline("B")).toBe("B");
  });

  it("builds the address from checked values only", () => {
    expect(parseScript("V01")).toBe("V01");
    expect(parseScript("V01&table=9")).toBeNull();
    const base = "ws://127.0.0.1:8004";
    expect(callUrl(base, { pipeline: "A", table: null, script: null })).toBe(`${base}/ws/call`);
    // The trace the call page started goes on in the voice service.
    const traceparent = `00-${"ab".repeat(16)}-${"cd".repeat(8)}-01`;
    expect(callUrl(base, { pipeline: "A", table: null, script: null, traceparent })).toBe(
      `${base}/ws/call?traceparent=${traceparent}`,
    );
    expect(callUrl(base, { pipeline: "B", table: 3, script: "V01" })).toBe(
      `${base}/ws/realtime?table=3&script=V01`,
    );
  });
});
