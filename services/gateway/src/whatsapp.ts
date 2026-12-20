// WhatsApp Cloud API client (pinned Graph API version).
// Official docs: https://developers.facebook.com/docs/whatsapp/cloud-api/messages
import { z } from "zod";

export const PINNED_GRAPH_VERSION = "v26.0";
export const GRAPH_BASE_URL = "https://graph.facebook.com";

export type TemplateMessageRequest = {
  to: string;
  name: string;
  languageCode: string;
  bodyParams: string[];
  buttonUrlSuffix?: string;
};

export type TextMessageRequest = {
  to: string;
  body: string;
};

export type SendMessageResult = {
  messageId: string;
};

export interface WhatsappClient {
  sendTemplate(req: TemplateMessageRequest): Promise<SendMessageResult>;
  sendText(req: TextMessageRequest): Promise<SendMessageResult>;
}

const sendResponseSchema = z.object({
  messages: z.array(z.object({ id: z.string().min(1) })).min(1),
});

export class WhatsappApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly providerCode?: number,
  ) {
    super(message);
    this.name = "WhatsappApiError";
  }
}

export class HttpWhatsappClient implements WhatsappClient {
  private readonly endpoint: string;

  constructor(
    private readonly config: {
      phoneNumberId: string;
      accessToken: string;
      graphVersion?: string;
      baseUrl?: string;
    },
    private readonly fetchImpl: typeof fetch = fetch,
  ) {
    const version = config.graphVersion ?? PINNED_GRAPH_VERSION;
    const base = (config.baseUrl ?? GRAPH_BASE_URL).replace(/\/$/, "");
    this.endpoint = `${base}/${version}/${encodeURIComponent(config.phoneNumberId)}/messages`;
  }

  async sendTemplate(req: TemplateMessageRequest): Promise<SendMessageResult> {
    const components: Record<string, unknown>[] = [];
    if (req.bodyParams.length > 0) {
      components.push({
        type: "body",
        parameters: req.bodyParams.map((text) => ({ type: "text", text })),
      });
    }
    if (req.buttonUrlSuffix !== undefined) {
      components.push({
        type: "button",
        sub_type: "url",
        index: "0",
        parameters: [{ type: "text", text: req.buttonUrlSuffix }],
      });
    }
    return this.post({
      messaging_product: "whatsapp",
      recipient_type: "individual",
      to: req.to,
      type: "template",
      template: {
        name: req.name,
        language: { code: req.languageCode },
        components,
      },
    });
  }

  async sendText(req: TextMessageRequest): Promise<SendMessageResult> {
    return this.post({
      messaging_product: "whatsapp",
      recipient_type: "individual",
      to: req.to,
      type: "text",
      text: { preview_url: false, body: req.body },
    });
  }

  private async post(payload: Record<string, unknown>): Promise<SendMessageResult> {
    const res = await this.fetchImpl(this.endpoint, {
      method: "POST",
      headers: {
        authorization: `Bearer ${this.config.accessToken}`,
        "content-type": "application/json",
      },
      body: JSON.stringify(payload),
    });
    const text = await res.text();
    let json: unknown;
    try {
      json = JSON.parse(text);
    } catch {
      json = undefined;
    }
    if (!res.ok) {
      const errObj =
        json && typeof json === "object" && "error" in json
          ? (json as { error?: { code?: number; message?: string } }).error
          : undefined;
      throw new WhatsappApiError(
        errObj?.message ?? `WhatsApp API HTTP ${String(res.status)}`,
        res.status,
        errObj?.code,
      );
    }
    const parsed = sendResponseSchema.safeParse(json);
    const first = parsed.success ? parsed.data.messages[0] : undefined;
    if (!first) {
      throw new WhatsappApiError("unexpected WhatsApp API response", res.status);
    }
    return { messageId: first.id };
  }
}
