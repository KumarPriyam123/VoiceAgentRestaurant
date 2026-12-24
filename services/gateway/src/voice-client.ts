// Internal client to services/voice for streaming consented call recordings (P10, I7).
import { outboundHeaders } from "./tracing.js";

export interface VoiceRecordingResponse {
  status: number;
  contentType: string;
  contentLength: string | null;
  contentRange: string | null;
  acceptRanges: string | null;
  body: ReadableStream<Uint8Array> | null;
}

export interface VoiceClient {
  fetchRecording(
    callId: string,
    track: "guest" | "assistant",
    rangeHeader?: string,
  ): Promise<VoiceRecordingResponse>;
  /** Delete everything kept about a call; the HTTP status says how it went. */
  deleteCall(callId: string): Promise<number>;
}

export class HttpVoiceClient implements VoiceClient {
  private readonly baseUrl: string;

  constructor(
    baseUrl: string,
    private readonly token: string,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
  }

  async fetchRecording(
    callId: string,
    track: "guest" | "assistant",
    rangeHeader?: string,
  ): Promise<VoiceRecordingResponse> {
    const headers: Record<string, string> = {
      ...outboundHeaders(),
      authorization: `Bearer ${this.token}`,
    };
    if (rangeHeader) headers.range = rangeHeader;
    const res = await this.fetchImpl(
      `${this.baseUrl}/internal/recordings/${encodeURIComponent(callId)}/${encodeURIComponent(track)}`,
      { method: "GET", headers },
    );
    return {
      status: res.status,
      contentType: res.headers.get("content-type") ?? "audio/wav",
      contentLength: res.headers.get("content-length"),
      contentRange: res.headers.get("content-range"),
      acceptRanges: res.headers.get("accept-ranges"),
      body: res.body,
    };
  }

  async deleteCall(callId: string): Promise<number> {
    const res = await this.fetchImpl(
      `${this.baseUrl}/internal/calls/${encodeURIComponent(callId)}`,
      {
        method: "DELETE",
        headers: { ...outboundHeaders(), authorization: `Bearer ${this.token}` },
      },
    );
    await res.body?.cancel();
    return res.status;
  }
}
