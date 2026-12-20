"""WebSocket WhatsApp contact capture: requires explicit consent, returns masked phone."""

from __future__ import annotations

from pathlib import Path

from voice_testkit import Guest, serve, settings

from orderbol_voice.fakes import FakeAgent, FakeCalls, FakeStt, FakeTts
from orderbol_voice.main import create_app
from orderbol_voice.vad import EnergyVad


async def test_websocket_contact_message_requires_consent_and_acknowledges_masked(
    tmp_path: Path,
) -> None:
    app = create_app(
        settings(tmp_path),
        stt=FakeStt(),
        tts=FakeTts(),
        agent=FakeAgent(),
        calls=FakeCalls(),
        vad=EnergyVad,
    )
    async with serve(app) as base, Guest.call(base) as guest:
        await guest.until("session")

        # Without explicit consent: refused.
        await guest.send({"type": "contact", "phone": "9876543210", "whatsapp_consent": False})
        err = await guest.until("error")
        assert err["code"] == "CONSENT_REQUIRED"

        # With explicit consent: stored and acknowledged with masked phone only.
        await guest.send({"type": "contact", "phone": "+91 98765 43210", "whatsapp_consent": True})
        saved = await guest.until("contact_saved")
        assert saved["masked_phone"] == "**********10"
        assert "9876543210" not in str(saved)

        await guest.send({"type": "end"})
        await guest.until("ended")
