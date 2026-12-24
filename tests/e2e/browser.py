"""The guest of ``run.py --browser``: a real Chrome on the real call page.

Everything the page does is the page's own: its capture and playback worklets, its socket,
its captions. Only the microphone is replaced, by a sound the test switches on and off, so
that the guest "speaks" when it is their turn. A second window shows the kitchen screen.

With ``record`` both windows are filmed into one animated image (the README's).
"""

from __future__ import annotations

import asyncio
import io
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from PIL import Image
from playwright.async_api import Page, async_playwright, expect

GUEST_VIEW = {"width": 840, "height": 1120}
KITCHEN_VIEW = {"width": 600, "height": 1120}
SCALE = 0.65  # of the recording
FRAME_S = 0.25
SPOKEN_MS = 900
YOUR_TURN = "Your turn: speak any time"

# getUserMedia answers with a stream that is silent until the test calls speak().
MICROPHONE = """
(() => {
  let volume;
  navigator.mediaDevices.getUserMedia = async () => {
    const ctx = new AudioContext();
    await ctx.resume();
    const voice = new OscillatorNode(ctx, { frequency: 220 });
    volume = new GainNode(ctx, { gain: 0 });
    const out = new MediaStreamAudioDestinationNode(ctx);
    voice.connect(volume).connect(out);
    voice.start();
    return out.stream;
  };
  window.speak = async (ms) => {
    volume.gain.value = 0.3;
    await new Promise((done) => setTimeout(done, ms));
    volume.gain.value = 0;
  };
})();
"""


class BrowserGuest:
    def __init__(self, page: Page, kitchen: Page, web: str) -> None:
        self.page = page
        self.kitchen = kitchen
        self.web = web
        self.call_id = ""

    async def order(self, said: tuple[str, ...], *, phone: str, code: str | None) -> str:
        """Make the call; returns its trace id."""
        page = self.page
        await self.kitchen.goto(f"{self.web}/kitchen")
        await page.goto(f"{self.web}/call?table=3")
        found = re.search(r"00-([0-9a-f]{32})-[0-9a-f]{16}-01", await page.content())
        assert found, "the page has no trace"
        await page.get_by_label("WhatsApp phone number").fill(phone)
        await page.get_by_role("checkbox").check()
        if code is not None:
            await page.get_by_label("Invite code").fill(code)
        # Enabled once the bot check has passed.
        await page.get_by_role("button", name="Start call").click(timeout=20_000)

        captions = page.get_by_role("list", name="Captions")
        for words in said:
            await expect(page.get_by_text(YOUR_TURN)).to_be_visible(timeout=20_000)
            await asyncio.sleep(0.6)  # a guest does not answer at once
            await page.evaluate(f"window.speak({SPOKEN_MS})")
            await expect(captions.get_by_text(words, exact=True)).to_be_visible(timeout=10_000)
        await expect(page.get_by_text(re.compile(r"Order CC-\d+-\d+ placed"))).to_be_visible(
            timeout=15_000
        )
        # Pushed to the kitchen: its page is not reloaded.
        await expect(self.kitchen.get_by_text(re.compile(r"CC-\d+-\d+")).first).to_be_visible(
            timeout=10_000
        )
        await expect(page.get_by_text(YOUR_TURN)).to_be_visible(timeout=20_000)
        await asyncio.sleep(1.5)
        await page.get_by_role("button", name="End call").click()
        await expect(page.get_by_text("Call id:")).to_be_visible(timeout=10_000)
        self.call_id = str(
            await page.locator("p", has_text="Call id:").locator("span").inner_text()
        )
        return found.group(1)

    async def delete_call(self) -> None:
        await self.page.get_by_role("link", name="Delete this call").click()
        await expect(self.page.get_by_label("Call id")).to_have_value(self.call_id)
        await self.page.get_by_role("button", name="Delete this call").click()
        await expect(self.page.get_by_text("Your call is deleted.")).to_be_visible(timeout=15_000)


async def _film(pages: list[Page], frames: list[tuple[float, list[bytes]]]) -> None:
    while True:
        started = time.monotonic()
        shots = [await page.screenshot(type="jpeg", quality=90) for page in pages]
        frames.append((started, shots))
        await asyncio.sleep(max(0.0, FRAME_S - (time.monotonic() - started)))


def _save(frames: list[tuple[float, list[bytes]]], target: Path) -> None:
    """Both windows side by side; frames that look like the one before are merged."""
    images: list[Image.Image] = []
    shown_ms: list[int] = []
    last: list[bytes] | None = None
    for index, (at, shots) in enumerate(frames):
        until = frames[index + 1][0] if index + 1 < len(frames) else at + 3
        ms = round((until - at) * 1000)
        if shots == last:
            shown_ms[-1] += ms
            continue
        last = shots
        parts = [Image.open(io.BytesIO(shot)).convert("RGB") for shot in shots]
        whole = Image.new("RGB", (sum(p.width for p in parts), parts[0].height))
        left = 0
        for part in parts:
            whole.paste(part, (left, 0))
            left += part.width
        size = (round(whole.width * SCALE), round(whole.height * SCALE))
        images.append(whole.resize(size, Image.Resampling.LANCZOS).quantize(128, dither=0))
        shown_ms.append(ms)
    target.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(
        target, save_all=True, append_images=images[1:], duration=shown_ms, loop=0, optimize=True
    )


@asynccontextmanager
async def browser_guest(
    web: str, cookie: tuple[str, str], *, record: Path | None, say: Callable[[str], None]
) -> AsyncIterator[BrowserGuest]:
    async with async_playwright() as playwright:
        # The Chrome that is installed; GitHub's runners have one too.
        browser = await playwright.chromium.launch(channel="chrome", args=["--mute-audio"])
        page = await browser.new_page(viewport=GUEST_VIEW)
        await page.add_init_script(MICROPHONE)
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        staff = await browser.new_context(viewport=KITCHEN_VIEW)
        await staff.add_cookies([{"name": cookie[0], "value": cookie[1], "url": web}])
        kitchen = await staff.new_page()
        frames: list[tuple[float, list[bytes]]] = []
        film = asyncio.create_task(_film([page, kitchen], frames)) if record else None
        try:
            yield BrowserGuest(page, kitchen, web)
        finally:
            if film is not None:
                film.cancel()
                await asyncio.gather(film, return_exceptions=True)
            await browser.close()
        assert not errors, f"the call page threw: {errors}"
        if record is not None:
            _save(frames, record)
            say(f"recorded {len(frames)} frames: {record}")
