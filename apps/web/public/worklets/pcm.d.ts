// Types for pcm.js (served as-is to the audio worklets).
export declare const TARGET_RATE: number;
export declare const FRAME_SAMPLES: number;

export type PlaybackEvent = {
  type: "started" | "done" | "stopped";
  seq: number;
  playedMs: number;
};

export declare class FrameEncoder {
  constructor(inputRate: number);
  push(input: Float32Array): Int16Array[];
}

export declare function upsample(pcm: Int16Array, fromRate: number, toRate: number): Float32Array;

export declare class SegmentPlayer {
  constructor(rate: number, maxSeconds?: number);
  buffered(): number;
  enqueue(seq: number, turn: number, samples: Float32Array): PlaybackEvent[];
  stop(turn: number): PlaybackEvent[];
  render(out: Float32Array): PlaybackEvent[];
}
