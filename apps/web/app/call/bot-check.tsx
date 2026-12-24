"use client";

import Script from "next/script";
import { useEffect, useRef, useState } from "react";

// Cloudflare Turnstile, rendered explicitly. The script must come from this address.
// https://developers.cloudflare.com/turnstile/get-started/client-side-rendering/
const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";

type Turnstile = {
  render: (
    container: HTMLElement,
    options: {
      sitekey: string;
      theme: "light"; // like the page
      callback: (token: string) => void;
      "expired-callback": () => void;
      "error-callback": () => void;
    },
  ) => string | undefined;
  remove: (widgetId: string) => void;
};

declare global {
  interface Window {
    turnstile?: Turnstile;
  }
}

/** Reports a token once the check has passed, and null when it is no longer good. A token
 * works once: give this component a new `key` to run the check again. */
export function BotCheck({
  siteKey,
  onToken,
}: {
  siteKey: string;
  onToken: (token: string | null) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const { turnstile } = window;
    if (!ready || !turnstile || !container.current) return;
    const widget = turnstile.render(container.current, {
      sitekey: siteKey,
      theme: "light",
      callback: onToken,
      "expired-callback": () => onToken(null),
      "error-callback": () => onToken(null),
    });
    return () => {
      if (widget !== undefined) turnstile.remove(widget);
      onToken(null);
    };
  }, [ready, siteKey, onToken]);

  return (
    <>
      <Script src={SCRIPT} onReady={() => setReady(true)} />
      <div ref={container} />
    </>
  );
}
