"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { upsample, type PlaybackEvent } from "../../public/worklets/pcm.js";
import { parseServerMessage, type AudioHeader, type ClientMessage } from "@/call/protocol";
import { initialView, reduce, rupees } from "@/call/state";

const SERVER_RATE = 16000;
// Frames waiting in the socket beyond this are dropped, never queued without a bound.
const MAX_SOCKET_BUFFER_BYTES = 64 * 1024;

type Live = {
  ws: WebSocket;
  ctx: AudioContext;
  playback: AudioWorkletNode;
  capture: AudioWorkletNode | null;
  stream: MediaStream | null;
};

export function CallPanel({ wsUrl, table }: { wsUrl: string; table: number | null }) {
  const [view, dispatch] = useReducer(reduce, initialView);
  const [muted, setMuted] = useState(false);
  const live = useRef<Live | null>(null);
  const mutedRef = useRef(false);

  const hangUp = useCallback(() => {
    const call = live.current;
    live.current = null;
    if (!call) return;
    call.stream?.getTracks().forEach((t) => t.stop());
    call.capture?.disconnect();
    call.playback.disconnect();
    void call.ctx.close();
    if (call.ws.readyState === WebSocket.OPEN || call.ws.readyState === WebSocket.CONNECTING) {
      call.ws.close(1000);
    }
  }, []);

  useEffect(() => hangUp, [hangUp]);

  const send = (ws: WebSocket, message: ClientMessage) => {
    if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
  };

  const openMic = async (call: Live) => {
    // The microphone opens only after the recording notice has played (I7).
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    if (live.current !== call) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    const source = call.ctx.createMediaStreamSource(stream);
    const capture = new AudioWorkletNode(call.ctx, "orderbol-capture");
    const silent = call.ctx.createGain();
    silent.gain.value = 0;
    source.connect(capture).connect(silent).connect(call.ctx.destination);
    capture.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
      const ws = call.ws;
      if (mutedRef.current || ws.readyState !== WebSocket.OPEN) return;
      if (ws.bufferedAmount > MAX_SOCKET_BUFFER_BYTES) return;
      ws.send(event.data);
    };
    call.stream = stream;
    call.capture = capture;
  };

  const start = async () => {
    dispatch({ type: "connecting" });
    try {
      const ctx = new AudioContext({ latencyHint: "interactive" });
      await ctx.audioWorklet.addModule("/worklets/playback.js");
      await ctx.audioWorklet.addModule("/worklets/capture.js");
      const playback = new AudioWorkletNode(ctx, "orderbol-playback", {
        numberOfInputs: 0,
        outputChannelCount: [1],
      });
      playback.connect(ctx.destination);
      const query = table === null ? "" : `?table=${table}`;
      const ws = new WebSocket(`${wsUrl}/ws/call${query}`);
      ws.binaryType = "arraybuffer";
      const call: Live = { ws, ctx, playback, capture: null, stream: null };
      live.current = call;
      let header: AudioHeader | null = null;

      playback.port.onmessage = (event: MessageEvent<PlaybackEvent>) => {
        const e = event.data;
        send(ws, { type: "playback", seq: e.seq, state: e.type, played_ms: e.playedMs });
        if (e.seq === 0 && e.type === "done") {
          openMic(call).catch(() => {
            dispatch({ type: "failed", message: "The microphone could not be opened." });
            send(ws, { type: "end" });
          });
        }
      };

      ws.onmessage = (event: MessageEvent<string | ArrayBuffer>) => {
        if (typeof event.data !== "string") {
          if (!header) return;
          const samples = upsample(new Int16Array(event.data), SERVER_RATE, ctx.sampleRate);
          playback.port.postMessage(
            { type: "enqueue", seq: header.seq, turn: header.turn ?? -1, samples },
            [samples.buffer],
          );
          dispatch({ type: "server", message: header });
          header = null;
          return;
        }
        const message = parseServerMessage(event.data);
        if (!message) return;
        if (message.type === "audio") {
          header = message;
          return;
        }
        if (message.type === "stop_audio") {
          playback.port.postMessage({ type: "stop", turn: message.turn });
        }
        dispatch({ type: "server", message });
      };
      ws.onclose = (event) => {
        dispatch({ type: "closed", code: event.code });
        if (live.current === call) hangUp();
      };
      await ctx.resume();
    } catch {
      dispatch({ type: "failed", message: "Audio could not start in this browser." });
      hangUp();
    }
  };

  const toggleMute = () => {
    const next = !muted;
    setMuted(next);
    mutedRef.current = next;
    if (live.current) send(live.current.ws, { type: "mute", muted: next });
  };

  const end = () => {
    if (live.current) send(live.current.ws, { type: "end" });
  };

  const active = view.status !== "idle" && view.status !== "ended";

  return (
    <div className="grid gap-6 md:grid-cols-[1fr_16rem]">
      <section className="flex flex-col gap-4">
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm">
          This call is recorded so we get your order right. Recordings and transcripts are
          deleted automatically. Your microphone turns on after this notice has played.
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {!active ? (
            <button
              type="button"
              onClick={() => void start()}
              className="rounded-md bg-stone-900 px-4 py-2 text-white"
            >
              {view.status === "ended" ? "Call again" : "Start call"}
            </button>
          ) : (
            <>
              <button
                type="button"
                onClick={toggleMute}
                aria-pressed={muted}
                className="rounded-md border border-stone-300 px-4 py-2"
              >
                {muted ? "Unmute" : "Mute"}
              </button>
              <button
                type="button"
                onClick={end}
                className="rounded-md bg-red-700 px-4 py-2 text-white"
              >
                End call
              </button>
            </>
          )}
          <span className="text-sm text-stone-600" aria-live="polite">
            {statusText(view.status, view.guestSpeaking)}
            {view.recording ? " · recording" : ""}
          </span>
        </div>
        {view.error ? <p className="text-sm text-red-700">{view.error}</p> : null}
        <ol className="flex flex-col gap-2" aria-label="Captions">
          {view.captions.map((c) => (
            <li
              key={c.key}
              className={
                c.role === "guest"
                  ? "self-end rounded-lg bg-stone-200 px-3 py-2"
                  : "self-start rounded-lg bg-white px-3 py-2 shadow-sm"
              }
            >
              {c.text}
              {c.interrupted ? (
                <span className="ml-2 text-xs text-stone-500">(interrupted)</span>
              ) : null}
            </li>
          ))}
        </ol>
      </section>
      <aside className="flex flex-col gap-3 rounded-lg border border-stone-200 bg-white p-4">
        <h2 className="font-medium">Your order</h2>
        {view.cart && view.cart.lines.length > 0 ? (
          <ul className="flex flex-col gap-1 text-sm">
            {view.cart.lines.map((line) => (
              <li key={line.item_id + line.options.join(",")} className="flex justify-between gap-2">
                <span>
                  {line.qty} × {line.name_en}
                  {line.options.length ? (
                    <span className="text-stone-500"> ({line.options.join(", ")})</span>
                  ) : null}
                </span>
                <span>{rupees(line.line_total_paise)}</span>
              </li>
            ))}
            <li className="mt-2 flex justify-between border-t pt-2 font-medium">
              <span>Total (with tax)</span>
              <span>{rupees(view.cart.total_paise)}</span>
            </li>
          </ul>
        ) : (
          <p className="text-sm text-stone-500">Nothing yet.</p>
        )}
        {view.order ? (
          <p className="rounded-md bg-green-50 p-2 text-sm text-green-800">
            Order {view.order.number ?? ""} placed
            {view.order.totalPaise !== null ? `, ${rupees(view.order.totalPaise)}` : ""}.
          </p>
        ) : null}
        {view.handoff ? (
          <p className="rounded-md bg-amber-50 p-2 text-sm">A staff member will help you.</p>
        ) : null}
      </aside>
    </div>
  );
}

function statusText(status: string, speaking: boolean): string {
  if (speaking) return "Listening…";
  switch (status) {
    case "connecting":
      return "Connecting…";
    case "notice":
      return "Playing the recording notice";
    case "listening":
      return "Your turn: speak any time";
    case "thinking":
      return "Thinking…";
    case "speaking":
      return "Speaking (you can interrupt)";
    case "ended":
      return "Call ended";
    default:
      return "";
  }
}
