// PCM helpers for the call page's audio worklets (and their unit tests).
// Plain JavaScript: worklets load as-is from /worklets/, without a build step.

/** The voice service's audio format: 16 kHz mono PCM16, 20 ms frames. */
export const TARGET_RATE = 16000;
export const FRAME_SAMPLES = 320;

/**
 * Turns microphone audio at the AudioContext's rate into 20 ms PCM16 frames at
 * 16 kHz. Each output sample is the average of the input samples it covers, a
 * cheap low-pass that keeps 48 kHz speech from aliasing.
 */
export class FrameEncoder {
  /** @param {number} inputRate */
  constructor(inputRate) {
    if (!(inputRate >= TARGET_RATE)) throw new Error("input rate must be at least 16 kHz");
    this.step = inputRate / TARGET_RATE;
    this.pos = 0;
    this.rest = new Float32Array(0);
    this.frame = new Int16Array(FRAME_SAMPLES);
    this.filled = 0;
  }

  /**
   * @param {Float32Array} input
   * @returns {Int16Array[]} complete frames, each a new array
   */
  push(input) {
    const buf = new Float32Array(this.rest.length + input.length);
    buf.set(this.rest);
    buf.set(input, this.rest.length);
    const frames = [];
    let start = this.pos;
    while (start + this.step <= buf.length) {
      const from = Math.floor(start);
      const to = Math.max(from + 1, Math.floor(start + this.step));
      let sum = 0;
      for (let i = from; i < to; i++) sum += buf[i];
      const value = Math.max(-1, Math.min(1, sum / (to - from)));
      this.frame[this.filled++] = Math.round(value * 32767);
      if (this.filled === FRAME_SAMPLES) {
        frames.push(this.frame);
        this.frame = new Int16Array(FRAME_SAMPLES);
        this.filled = 0;
      }
      start += this.step;
    }
    const used = Math.floor(start);
    this.rest = buf.slice(used);
    this.pos = start - used;
    return frames;
  }
}

/**
 * Linear resampling of PCM16 to float samples at the AudioContext's rate.
 * @param {Int16Array} pcm
 * @param {number} fromRate
 * @param {number} toRate
 * @returns {Float32Array}
 */
export function upsample(pcm, fromRate, toRate) {
  const length = Math.round((pcm.length * toRate) / fromRate);
  const out = new Float32Array(length);
  const ratio = fromRate / toRate;
  for (let i = 0; i < length; i++) {
    const x = i * ratio;
    const j = Math.floor(x);
    const a = (pcm[j] ?? 0) / 32768;
    const b = (pcm[Math.min(j + 1, pcm.length - 1)] ?? 0) / 32768;
    out[i] = a + (b - a) * (x - j);
  }
  return out;
}

/**
 * The assistant's audio segments, played in order with a bounded buffer. Reports
 * when each segment starts, ends or is stopped, with the milliseconds played.
 */
export class SegmentPlayer {
  /**
   * @param {number} rate AudioContext sample rate
   * @param {number} maxSeconds buffered audio beyond this is refused
   */
  constructor(rate, maxSeconds = 30) {
    this.rate = rate;
    this.maxSamples = Math.round(rate * maxSeconds);
    /** @type {{seq: number, turn: number, samples: Float32Array, offset: number}[]} */
    this.queue = [];
    /** @type {number[]} */
    this.stoppedTurns = [];
  }

  buffered() {
    return this.queue.reduce((n, s) => n + s.samples.length - s.offset, 0);
  }

  /** @param {number} samples */
  ms(samples) {
    return Math.round((samples / this.rate) * 10000) / 10;
  }

  /**
   * @param {number} seq
   * @param {number} turn
   * @param {Float32Array} samples
   */
  enqueue(seq, turn, samples) {
    if (this.stoppedTurns.includes(turn) || this.buffered() + samples.length > this.maxSamples) {
      return [{ type: "stopped", seq, playedMs: 0 }];
    }
    this.queue.push({ seq, turn, samples, offset: 0 });
    return [];
  }

  /** Stop every segment of a turn, including any that arrive later. @param {number} turn */
  stop(turn) {
    this.stoppedTurns.push(turn);
    if (this.stoppedTurns.length > 16) this.stoppedTurns.shift();
    const events = [];
    for (const s of this.queue) {
      if (s.turn === turn) events.push({ type: "stopped", seq: s.seq, playedMs: this.ms(s.offset) });
    }
    this.queue = this.queue.filter((s) => s.turn !== turn);
    return events;
  }

  /** Fill one render quantum. @param {Float32Array} out */
  render(out) {
    const events = [];
    let written = 0;
    while (written < out.length && this.queue.length > 0) {
      const s = this.queue[0];
      if (s.offset === 0) events.push({ type: "started", seq: s.seq, playedMs: 0 });
      const n = Math.min(out.length - written, s.samples.length - s.offset);
      out.set(s.samples.subarray(s.offset, s.offset + n), written);
      s.offset += n;
      written += n;
      if (s.offset >= s.samples.length) {
        events.push({ type: "done", seq: s.seq, playedMs: this.ms(s.samples.length) });
        this.queue.shift();
      }
    }
    out.fill(0, written);
    return events;
  }
}
