import { describe, expect, it } from "vitest";

import {
  FRAME_SAMPLES,
  FrameEncoder,
  SegmentPlayer,
  upsample,
} from "../public/worklets/pcm.js";

function sine(rate: number, ms: number, freq = 440, amp = 0.5): Float32Array {
  const n = Math.round((rate * ms) / 1000);
  return Float32Array.from({ length: n }, (_, i) => amp * Math.sin((2 * Math.PI * freq * i) / rate));
}

describe("FrameEncoder", () => {
  it("turns 48 kHz audio into 20 ms frames at 16 kHz across uneven chunks", () => {
    const encoder = new FrameEncoder(48000);
    const audio = sine(48000, 1000);
    const frames: Int16Array[] = [];
    for (let i = 0; i < audio.length; i += 128) frames.push(...encoder.push(audio.subarray(i, i + 128)));
    expect(frames).toHaveLength(50);
    expect(frames.every((f) => f.length === FRAME_SAMPLES)).toBe(true);
    const peak = Math.max(...frames.flatMap((f) => Array.from(f, Math.abs)));
    expect(peak).toBeGreaterThan(15000);
    expect(peak).toBeLessThanOrEqual(16384);
  });

  it("handles 44.1 kHz and refuses rates below 16 kHz", () => {
    const encoder = new FrameEncoder(44100);
    expect(encoder.push(sine(44100, 1000))).toHaveLength(50);
    expect(() => new FrameEncoder(8000)).toThrow();
  });

  it("averages away a tone above the 8 kHz Nyquist limit", () => {
    const encoder = new FrameEncoder(48000);
    const frames = encoder.push(sine(48000, 200, 16000));
    const peak = Math.max(...frames.flatMap((f) => Array.from(f, Math.abs)));
    expect(peak).toBeLessThan(500);
  });
});

describe("upsample", () => {
  it("keeps duration and level", () => {
    const pcm = Int16Array.from({ length: 1600 }, () => 16384);
    const out = upsample(pcm, 16000, 48000);
    expect(out).toHaveLength(4800);
    expect(out[100]).toBeCloseTo(0.5, 3);
  });
});

describe("SegmentPlayer", () => {
  const rate = 1000; // one sample per ms keeps the arithmetic readable

  it("plays segments in order and reports start and end", () => {
    const player = new SegmentPlayer(rate);
    player.enqueue(1, 1, new Float32Array(150).fill(0.1));
    player.enqueue(2, 1, new Float32Array(50).fill(0.2));
    const out = new Float32Array(128);
    expect(player.render(out)).toEqual([{ type: "started", seq: 1, playedMs: 0 }]);
    const events = player.render(out);
    expect(events).toEqual([
      { type: "done", seq: 1, playedMs: 150 },
      { type: "started", seq: 2, playedMs: 0 },
      { type: "done", seq: 2, playedMs: 50 },
    ]);
    expect(out[100]).toBe(0); // silence after the last segment
  });

  it("stops a turn with the time played, including segments that arrive later", () => {
    const player = new SegmentPlayer(rate);
    player.enqueue(3, 2, new Float32Array(300));
    player.enqueue(4, 2, new Float32Array(300));
    player.render(new Float32Array(128));
    expect(player.stop(2)).toEqual([
      { type: "stopped", seq: 3, playedMs: 128 },
      { type: "stopped", seq: 4, playedMs: 0 },
    ]);
    expect(player.enqueue(5, 2, new Float32Array(10))).toEqual([
      { type: "stopped", seq: 5, playedMs: 0 },
    ]);
    expect(player.buffered()).toBe(0);
  });

  it("refuses audio beyond its bound", () => {
    const player = new SegmentPlayer(rate, 1);
    expect(player.enqueue(1, 1, new Float32Array(900))).toEqual([]);
    expect(player.enqueue(2, 1, new Float32Array(200))).toEqual([
      { type: "stopped", seq: 2, playedMs: 0 },
    ]);
  });
});
