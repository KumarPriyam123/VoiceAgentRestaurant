"""WebSocket WhatsApp contact capture: requires explicit consent, returns masked phone."""

from __future__ import annotations

from pathlib import Path

import httpx2
from voice_testkit import Guest, serve, settings

from orderbol_voice.clients import HttpCalls
from orderbol_voice.fakes import FakeAgent, FakeCalls, FakeStt, FakeTts, reply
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


async def test_a_number_given_after_the_order_goes_to_the_order(tmp_path: Path) -> None:
    """Its cart is closed by then: attaching to the cart was refused as a bad number."""
    cart = {"id": "cart-1", "version": 1, "lines": [], "total_paise": 6300}
    agent = FakeAgent(
        [
            reply("Likh liya.", done={"cart": cart}),
            reply("Order ho gaya.", done={"stage": "placed", "order": {"id": "order-1"}}),
            reply("Ek aur.", done={"cart": {**cart, "id": "cart-2"}, "order": {"id": "order-1"}}),
        ]
    )
    calls = FakeCalls()
    app = create_app(
        settings(tmp_path),
        stt=FakeStt(["ek naan", "haan", "ek chai bhi"]),
        tts=FakeTts(),
        agent=agent,
        calls=calls,
        vad=EnergyVad,
    )
    contact = {"type": "contact", "phone": "9876543210", "whatsapp_consent": True}
    async with serve(app) as base, Guest.call(base) as guest:
        await guest.consent()
        for turn in (1, 2, 3):
            await guest.speak()
            await guest.played((await guest.until("audio", turn=turn))["seq"])
            await guest.until("marks", turn=turn)
            await guest.send(contact)
            await guest.until("contact_saved")
    assert calls.contact_for == [("cart-1", None), ("cart-1", "order-1"), ("cart-2", None)]


async def test_core_is_asked_about_the_order_the_cart_or_neither() -> None:
    asked: list[str] = []

    def core(request: httpx2.Request) -> httpx2.Response:
        asked.append(f"{request.method} {request.url.path}")
        return httpx2.Response(200, json={"contact": {}, "phone_hash": "x"})

    calls = HttpCalls("http://core", "t", transport=httpx2.MockTransport(core))
    given = {"phone": "9876543210", "whatsapp_consent": True}
    await calls.register_contact(**given, cart_id="c1", order_id="o1")
    await calls.register_contact(**given, cart_id="c1")
    await calls.register_contact(**given)
    await calls.aclose()
    assert asked == ["PUT /orders/o1/contact", "PUT /carts/c1/contact", "POST /contacts"]
