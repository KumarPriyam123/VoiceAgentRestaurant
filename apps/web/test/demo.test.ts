import { describe, expect, it } from "vitest";

import { deleteCall, requestPass } from "../src/call/demo";
import { callUrl, closeReason } from "../src/call/state";

const DEMO = { gatewayUrl: "http://gw", siteKey: "k" };

function answers(status: number, body?: unknown) {
  const sent: { url: unknown; init: RequestInit | undefined }[] = [];
  const fetchImpl: typeof fetch = (url, init) => {
    sent.push({ url, init });
    return Promise.resolve(
      body === undefined ? new Response(null, { status }) : Response.json(body, { status }),
    );
  };
  return { fetchImpl, sent };
}

const refused = (code: string) => ({ error: { code, message: "internal wording" } });

describe("public demo", () => {
  it("exchanges the code for a pass and puts it in the call's address", async () => {
    const { fetchImpl, sent } = answers(201, { token: "t+1", expires_in_s: 120 });
    const pass = await requestPass(DEMO, " abcd ", "bot", fetchImpl);
    expect(pass).toEqual({ token: "t+1" });
    expect(sent[0]?.url).toBe("http://gw/guest/passes");
    expect(JSON.parse(sent[0]?.init?.body as string)).toEqual({ code: "abcd", bot_token: "bot" });
    const call = { pipeline: "A", table: 4, script: null } as const;
    expect(callUrl("ws://v", { ...call, pass: "t+1" })).toBe("ws://v/ws/call?table=4&pass=t%2B1");
    expect(callUrl("ws://v", call)).not.toContain("pass");
  });

  it("tells the guest in plain words that the demo is paused", async () => {
    const { fetchImpl } = answers(503, refused("DEMO_PAUSED"));
    const answer = await requestPass(DEMO, "abcd", "bot", fetchImpl);
    expect(answer).toEqual({ message: expect.stringContaining("taking a break") as string });
  });

  it("never shows a server's own words", async () => {
    const odd: typeof fetch[] = [
      answers(500, refused("SOMETHING")).fetchImpl,
      answers(502).fetchImpl,
      answers(201, { unexpected: true }).fetchImpl,
      () => Promise.reject(new Error("ECONNREFUSED 10.0.0.1")),
    ];
    for (const fetchImpl of odd) {
      const message = "This is not working right now. Please try again later.";
      expect(await requestPass(DEMO, "abcd", "bot", fetchImpl)).toEqual({ message });
      if (fetchImpl !== odd[2]) expect(await deleteCall("http://gw", "id", fetchImpl)).toEqual({ message });
    }
  });

  it("deletes a call by its id and says so only when it is gone", async () => {
    const gone = answers(204);
    expect(await deleteCall("http://gw", " a/b ", gone.fetchImpl)).toBeNull();
    expect(gone.sent[0]?.url).toBe("http://gw/guest/calls/a%2Fb");
    const unknown = await deleteCall("http://gw", "x", answers(404, refused("CALL_NOT_FOUND")).fetchImpl);
    expect(unknown?.message).toContain("no call with this id");
  });

  it("explains a pass that came too late", () => {
    expect(closeReason(4403)).toContain("expired");
  });
});
