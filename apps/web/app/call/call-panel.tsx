"use client";

import { useCallback, useEffect, useReducer, useRef, useState } from "react";

import { upsample, type PlaybackEvent } from "../../public/worklets/pcm.js";
import { requestPass, type DemoSettings } from "@/call/demo";
import { canSubmitWhatsappContact, normalizeWhatsappPhone, WHATSAPP_CONSENT_TEXT } from "@/call/phone";
import { parseServerMessage, type AudioHeader, type ClientMessage } from "@/call/protocol";
import { offerCall, type RealtimePeer } from "@/call/realtime";
import { callUrl, initialView, reduce, rupees, type Pipeline } from "@/call/state";

import { BotCheck } from "./bot-check";

const SERVER_RATE = 16000;
// Frames waiting in the socket beyond this are dropped, never queued without a bound.
const MAX_SOCKET_BUFFER_BYTES = 64 * 1024;
const LOST_GRACE_MS = 3000;

type Live = {
  ws: WebSocket;
  ctx: AudioContext;
  playback: AudioWorkletNode;
  capture: AudioWorkletNode | null;
  stream: MediaStream | null;
  peer: RealtimePeer | null; // pipeline B
  voice: HTMLAudioElement | null; // pipeline B: plays the model's voice
};

type Props = {
  wsUrl: string;
  table: number | null;
  pipeline: Pipeline;
  script: string | null;
  traceparent: string | null;
  demo: DemoSettings | null; // set while the demo is public
};

export function CallPanel({ wsUrl, table, pipeline, script, traceparent, demo }: Props) {
  const [view, dispatch] = useReducer(reduce, initialView);
  const [muted, setMuted] = useState(false);
  const [phone, setPhone] = useState("");
  const [whatsappConsent, setWhatsappConsent] = useState(false);
  const [phoneError, setPhoneError] = useState<string | null>(null);
  const [inviteCode, setInviteCode] = useState("");
  const [botToken, setBotToken] = useState<string | null>(null);
  const [checks, setChecks] = useState(0); // a bot check is good for one attempt
  const live = useRef<Live | null>(null);
  const mutedRef = useRef(false);
  const contactRef = useRef<{ phone: string; consent: boolean }>({ phone: "", consent: false });
  useEffect(() => {
    contactRef.current = { phone, consent: whatsappConsent };
  }, [phone, whatsappConsent]);

  const hangUp = useCallback(() => {
    const call = live.current;
    live.current = null;
    if (!call) return;
    call.stream?.getTracks().forEach((t) => t.stop());
    call.capture?.disconnect();
    call.peer?.close();
    if (call.voice) call.voice.srcObject = null;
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

  /** The guest's microphone, or null if the call ended meanwhile. Opened only after the
   * recording notice has played (I7). */
  const openMic = async (call: Live): Promise<MediaStream | null> => {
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
      return null;
    }
    call.stream = stream;
    stream.getTracks().forEach((t) => (t.enabled = !mutedRef.current));
    return stream;
  };

  /** Pipeline A: microphone frames go over the WebSocket. */
  const sendMic = async (call: Live) => {
    const stream = await openMic(call);
    if (!stream) return;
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
    call.capture = capture;
  };

  /** Pipeline B: the microphone goes to the model over WebRTC. */
  const connectPeer = async (call: Live) => {
    const stream = await openMic(call);
    if (!stream) return;
    const peer = await offerCall(stream, {
      offer: (sdp) => send(call.ws, { type: "offer", sdp }),
      connected: () => send(call.ws, { type: "connected" }),
      voice: (voice) => {
        call.voice = new Audio();
        call.voice.srcObject = voice;
        void call.voice.play();
      },
      lost: () => {
        // The connection also drops when the voice service ends the call: give its
        // last message time to arrive before calling this a failure.
        setTimeout(() => {
          if (live.current !== call) return;
          dispatch({ type: "failed", message: "The voice connection was lost." });
          send(call.ws, { type: "end" });
        }, LOST_GRACE_MS);
      },
    });
    if (live.current === call) call.peer = peer;
    else peer.close();
  };

  const micFailed = (ws: WebSocket) => () => {
    dispatch({ type: "failed", message: "The microphone could not be opened." });
    send(ws, { type: "end" });
  };

  const start = async () => {
    dispatch({ type: "connecting" });
    try {
      // Created and resumed first: browsers allow sound only right after a click.
      const ctx = new AudioContext({ latencyHint: "interactive" });
      void ctx.resume();
      let pass: string | null = null;
      if (demo) {
        const answer = await requestPass(demo, inviteCode, botToken ?? "");
        setChecks((n) => n + 1);
        if ("message" in answer) {
          void ctx.close();
          dispatch({ type: "failed", message: answer.message });
          return;
        }
        pass = answer.token;
      }
      await ctx.audioWorklet.addModule("/worklets/playback.js");
      await ctx.audioWorklet.addModule("/worklets/capture.js");
      const playback = new AudioWorkletNode(ctx, "orderbol-playback", {
        numberOfInputs: 0,
        outputChannelCount: [1],
      });
      playback.connect(ctx.destination);
      const ws = new WebSocket(callUrl(wsUrl, { pipeline, table, script, traceparent, pass }));
      ws.binaryType = "arraybuffer";
      const call: Live = {
        ws,
        ctx,
        playback,
        capture: null,
        stream: null,
        peer: null,
        voice: null,
      };
      live.current = call;
      let header: AudioHeader | null = null;

      playback.port.onmessage = (event: MessageEvent<PlaybackEvent>) => {
        const e = event.data;
        send(ws, { type: "playback", seq: e.seq, state: e.type, played_ms: e.playedMs });
        if (pipeline === "A" && e.seq === 0 && e.type === "done") {
          sendMic(call).catch(micFailed(ws));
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
        } else if (message.type === "session") {
          const { phone: rawPhone, consent } = contactRef.current;
          const normalized = normalizeWhatsappPhone(rawPhone);
          if (consent && normalized) {
            send(ws, { type: "contact", phone: normalized, whatsapp_consent: true });
          }
        } else if (message.type === "consent" && pipeline === "B") {
          // Sent once the notice has played to its end; offers before it are refused.
          connectPeer(call).catch(micFailed(ws));
        } else if (message.type === "answer") {
          call.peer?.answer(message.sdp).catch(() => {
            dispatch({ type: "failed", message: "The voice connection could not start." });
            send(ws, { type: "end" });
          });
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
    live.current?.stream?.getTracks().forEach((t) => (t.enabled = !next));
    if (live.current) send(live.current.ws, { type: "mute", muted: next });
  };

  const end = () => {
    if (live.current) send(live.current.ws, { type: "end" });
  };

  const saveWhatsappContact = () => {
    if (!canSubmitWhatsappContact(phone, whatsappConsent)) {
      setPhoneError(
        whatsappConsent
          ? "Enter a valid 10-digit Indian mobile number (or E.164 number)."
          : "Please tick the consent box to receive WhatsApp updates.",
      );
      return;
    }
    setPhoneError(null);
    const normalized = normalizeWhatsappPhone(phone);
    if (normalized && live.current) {
      send(live.current.ws, { type: "contact", phone: normalized, whatsapp_consent: true });
    }
  };

  const active = view.status !== "idle" && view.status !== "ended";

  return (
    <div className="grid gap-6 md:grid-cols-[1fr_16rem]">
      <section className="flex flex-col gap-4">
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm">
          {pipeline === "A"
            ? "This call is recorded so we get your order right. Recordings and transcripts are deleted automatically."
            : "What you say is written down and saved so we get your order right. Transcripts are deleted automatically."}{" "}
          Your microphone turns on after this notice has played.
        </div>
        <div className="rounded-lg border border-stone-200 bg-white p-4 text-sm">
          <p className="font-medium text-stone-900">WhatsApp updates &amp; payment link (optional)</p>
          <div className="mt-2 flex flex-col gap-2">
            <input
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              value={phone}
              onChange={(e) => {
                setPhone(e.target.value);
                setPhoneError(null);
              }}
              placeholder="10-digit WhatsApp number (e.g. 9876543210)"
              aria-label="WhatsApp phone number"
              className="w-full max-w-xs rounded-md border border-stone-300 px-3 py-1.5 text-sm"
            />
            <label className="flex items-start gap-2 text-stone-700">
              <input
                type="checkbox"
                checked={whatsappConsent}
                onChange={(e) => {
                  setWhatsappConsent(e.target.checked);
                  setPhoneError(null);
                }}
                className="mt-1"
              />
              <span>{WHATSAPP_CONSENT_TEXT}</span>
            </label>
            {active ? (
              <div>
                <button
                  type="button"
                  onClick={saveWhatsappContact}
                  className="rounded-md border border-stone-300 px-3 py-1 text-xs font-medium"
                >
                  Save WhatsApp number
                </button>
              </div>
            ) : null}
            {phoneError ? <p className="text-xs text-red-700">{phoneError}</p> : null}
            {view.contactMasked ? (
              <p className="text-xs text-green-800">
                WhatsApp updates enabled for {view.contactMasked}.
              </p>
            ) : null}
          </div>
        </div>
        {demo && !active ? (
          <div className="flex flex-col gap-3 rounded-lg border border-stone-200 bg-white p-4 text-sm">
            <label className="flex flex-col gap-1 font-medium text-stone-900">
              Invite code
              <input
                value={inviteCode}
                onChange={(e) => setInviteCode(e.target.value)}
                autoComplete="off"
                autoCapitalize="characters"
                spellCheck={false}
                maxLength={40}
                placeholder="ABCD-EFGH-JKMN"
                className="w-full max-w-xs rounded-md border border-stone-300 px-3 py-1.5 font-mono font-normal"
              />
            </label>
            <p className="text-stone-600">
              Calls use paid services, so this demo is by invitation. A call lasts 3 minutes at most.
            </p>
            <BotCheck key={checks} siteKey={demo.siteKey} onToken={setBotToken} />
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-3">
          {!active ? (
            <button
              type="button"
              onClick={() => void start()}
              disabled={demo !== null && (!botToken || !inviteCode.trim())}
              className="rounded-md bg-stone-900 px-4 py-2 text-white disabled:opacity-50"
            >
              {view.status === "ended" && view.callId ? "Call again" : "Start call"}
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
            {view.status === "ended" && !view.callId
              ? ""
              : statusText(view.status, view.guestSpeaking)}
            {active && view.recording ? " · recording" : ""}
          </span>
        </div>
        {view.error ? (
          <p role="alert" className="text-sm text-red-700">
            {view.error}
          </p>
        ) : null}
        {view.status === "ended" && view.callId ? (
          <p className="text-sm text-stone-600">
            Call id: <span className="font-mono">{view.callId}</span>.{" "}
            <a className="underline" href={`/privacy#call=${view.callId}`}>
              Delete this call
            </a>
          </p>
        ) : null}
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
        ) : view.order ? null : (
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
