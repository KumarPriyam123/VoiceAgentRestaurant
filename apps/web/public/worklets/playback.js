// Plays the assistant's audio segments and reports their progress to the page.
/* global AudioWorkletProcessor, registerProcessor, sampleRate */
import { SegmentPlayer } from "./pcm.js";

class PlaybackProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.player = new SegmentPlayer(sampleRate);
    this.port.onmessage = (event) => {
      const m = event.data;
      if (m.type === "enqueue") this.post(this.player.enqueue(m.seq, m.turn, m.samples));
      else if (m.type === "stop") this.post(this.player.stop(m.turn));
    };
  }

  post(events) {
    for (const e of events) this.port.postMessage(e);
  }

  process(_inputs, outputs) {
    const output = outputs[0];
    const first = output && output[0];
    if (first) {
      this.post(this.player.render(first));
      for (let c = 1; c < output.length; c++) output[c].set(first);
    }
    return true;
  }
}

registerProcessor("orderbol-playback", PlaybackProcessor);
