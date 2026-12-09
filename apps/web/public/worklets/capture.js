// Microphone -> 20 ms PCM16 frames at 16 kHz, posted to the page as ArrayBuffers.
/* global AudioWorkletProcessor, registerProcessor, sampleRate */
import { FrameEncoder } from "./pcm.js";

class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.encoder = new FrameEncoder(sampleRate);
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      for (const frame of this.encoder.push(channel)) {
        this.port.postMessage(frame.buffer, [frame.buffer]);
      }
    }
    return true;
  }
}

registerProcessor("orderbol-capture", CaptureProcessor);
