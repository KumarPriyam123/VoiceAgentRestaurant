// Thin Telegram Bot API client for owner daily digests and error alerts (P11).
// Behind an interface so unit tests use an in-memory fake and make zero network calls.
export interface TelegramSendResult {
  messageId: number;
}

export interface TelegramClient {
  sendMessage(text: string): Promise<TelegramSendResult>;
}

export class HttpTelegramClient implements TelegramClient {
  constructor(
    private readonly botToken: string,
    private readonly chatId: string,
    private readonly fetchImpl: typeof fetch = fetch,
  ) {}

  async sendMessage(text: string): Promise<TelegramSendResult> {
    const url = `https://api.telegram.org/bot${encodeURIComponent(this.botToken)}/sendMessage`;
    const res = await this.fetchImpl(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        chat_id: this.chatId,
        text,
        disable_web_page_preview: true,
      }),
    });
    const body = (await res.json().catch(() => null)) as {
      ok?: boolean;
      result?: { message_id?: number };
      description?: string;
    } | null;
    if (!res.ok || !body?.ok) {
      throw new Error(
        `Telegram sendMessage failed (HTTP ${String(res.status)}): ${body?.description ?? "unknown"}`,
      );
    }
    return { messageId: body.result?.message_id ?? 0 };
  }
}
