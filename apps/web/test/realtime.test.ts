import { describe, expect, it } from "vitest";

import { offerCall, type Peer } from "../src/call/realtime";

class FakePeer {
  connectionState: RTCPeerConnectionState = "new";
  localDescription: { sdp: string } | null = null;
  ontrack: Peer["ontrack"] = null;
  onconnectionstatechange: Peer["onconnectionstatechange"] = null;
  tracks: unknown[] = [];
  remote: unknown = null;
  closed = false;

  addTrack(track: MediaStreamTrack) {
    this.tracks.push(track);
    return {} as RTCRtpSender;
  }
  async createOffer() {
    return { type: "offer" as const, sdp: `offer with ${this.tracks.length} track` };
  }
  async setLocalDescription(description?: { sdp?: string }) {
    this.localDescription = { sdp: description?.sdp ?? "" };
  }
  async setRemoteDescription(description: unknown) {
    this.remote = description;
  }
  close() {
    this.closed = true;
    this.become("closed"); // some browsers report their own close
  }
  become(state: RTCPeerConnectionState) {
    this.connectionState = state;
    this.onconnectionstatechange?.(new Event("connectionstatechange"));
  }
}

async function start() {
  const fake = new FakePeer();
  const log: string[] = [];
  const mic = { getAudioTracks: () => [{ kind: "audio" }] } as unknown as MediaStream;
  const peer = await offerCall(
    mic,
    {
      offer: (sdp) => log.push(sdp),
      connected: () => log.push("connected"),
      voice: () => log.push("voice"),
      lost: () => log.push("lost"),
    },
    () => fake as unknown as Peer,
  );
  return { fake, log, peer };
}

describe("pipeline B in the browser", () => {
  it("offers the microphone, takes the answer and reports the connection once", async () => {
    const { fake, log, peer } = await start();
    expect(log).toEqual(["offer with 1 track"]);
    await peer.answer("the answer");
    expect(fake.remote).toEqual({ type: "answer", sdp: "the answer" });
    fake.ontrack?.({ streams: [{}] } as unknown as RTCTrackEvent);
    fake.become("connecting");
    fake.become("connected");
    fake.become("disconnected"); // a short network gap recovers by itself
    fake.become("connected");
    expect(log).toEqual(["offer with 1 track", "voice", "connected"]);
  });

  it("reports a lost connection, but not its own hang-up", async () => {
    const lost = await start();
    lost.fake.become("failed");
    lost.fake.become("closed");
    expect(lost.log.filter((e) => e === "lost")).toHaveLength(1);

    const hungUp = await start();
    hungUp.peer.close();
    expect(hungUp.fake.closed).toBe(true);
    expect(hungUp.log).not.toContain("lost");
  });
});
