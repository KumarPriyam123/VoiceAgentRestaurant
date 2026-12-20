// Pipeline B in the browser: the guest's microphone and the model's voice travel over
// WebRTC. Only SDP goes through our own WebSocket; the voice service makes the call with
// OpenAI, so this page never holds a credential. No data channel is opened either: the
// page neither reads the session's events nor sends any (docs/voice-protocol.md).

/** The parts of RTCPeerConnection used here, so tests can pass a fake. */
export type Peer = Pick<
  RTCPeerConnection,
  "addTrack" | "createOffer" | "setLocalDescription" | "setRemoteDescription" | "close"
> & {
  connectionState: RTCPeerConnectionState;
  localDescription: { sdp: string } | null;
  ontrack: ((event: RTCTrackEvent) => void) | null;
  onconnectionstatechange: ((event: Event) => void) | null;
};

export type PeerEvents = {
  offer: (sdp: string) => void;
  voice: (stream: MediaStream) => void; // the model's voice
  connected: () => void; // once
  lost: () => void; // once; not after close()
};

export type RealtimePeer = {
  answer: (sdp: string) => Promise<void>;
  close: () => void;
};

/** Offer the guest's microphone over WebRTC. The answer arrives later, by WebSocket. */
export async function offerCall(
  mic: MediaStream,
  events: PeerEvents,
  create: () => Peer = () => new RTCPeerConnection(),
): Promise<RealtimePeer> {
  const peer = create();
  let connected = false;
  let over = false;
  const close = () => {
    over = true;
    peer.close();
  };
  peer.ontrack = (event) => {
    const stream = event.streams[0];
    if (stream && !over) events.voice(stream);
  };
  peer.onconnectionstatechange = () => {
    if (over) return;
    if (peer.connectionState === "connected" && !connected) {
      connected = true;
      events.connected();
    } else if (peer.connectionState === "failed" || peer.connectionState === "closed") {
      over = true;
      events.lost();
    }
  };
  for (const track of mic.getAudioTracks()) peer.addTrack(track, mic);
  await peer.setLocalDescription(await peer.createOffer());
  const sdp = peer.localDescription?.sdp;
  if (!sdp) {
    close();
    throw new Error("the browser made no offer");
  }
  if (!over) events.offer(sdp);
  return { answer: (answer) => peer.setRemoteDescription({ type: "answer", sdp: answer }), close };
}
