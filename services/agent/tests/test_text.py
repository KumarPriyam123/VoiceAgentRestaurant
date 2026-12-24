"""The rule layer: confirm gate, router, language, guards, money."""

import pytest

from orderbol_agent.text import Language, Speaker, detect_language, route_by_rules, template
from orderbol_core.domain.readback import format_inr
from orderbol_ordering.rules import gate_by_rules, inr, unsafe_allergen_claim


@pytest.mark.parametrize(
    ("reply", "verdict"),
    [
        ("yes", "yes"),
        ("Haan ji, kar do", "yes"),
        ("ok place it", "yes"),
        ("theek hai", "yes"),
        ("हाँ, कर दो", "yes"),
        ("yes please go ahead", "yes"),
        ("nahi", "no"),
        ("no wait", "no"),
        ("cancel", "no"),
        ("नहीं", "no"),
        ("haan, aur ek naan", "change"),
        ("yes but 2 lassi", "change"),
        ("ek naan kam karo", "change"),
        ("no, add raita", "change"),
        ("yes without onion", "change"),
        ("haan haan, do roti aur", "change"),
        ("hmm", None),
        ("yes I think so, maybe", None),
        ("", "other"),
    ],
)
def test_gate_rules(reply: str, verdict: str | None) -> None:
    assert gate_by_rules(reply) == verdict


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("that's all", "checkout"),
        ("bas itna hi", "checkout"),
        ("order kar do", "checkout"),
        ("bas ek naan aur", None),
        ("can I talk to a waiter", "handoff"),
        ("does it have peanuts", "question"),
        ("मुझे मूंगफली से एलर्जी है", "question"),
        ("hello", "smalltalk"),
        ("2 butter naan", None),
    ],
)
def test_router_rules(text: str, intent: str | None) -> None:
    assert route_by_rules(text) == intent


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("two butter naan please", "en"),
        ("do butter naan dena", "hinglish"),
        ("मुझे दो नान चाहिए", "hi"),
        ("2", "hinglish"),
    ],
)
def test_language(text: str, language: str) -> None:
    assert detect_language(text, previous="hinglish") == language


@pytest.mark.parametrize(
    "sentence",
    [
        "It is safe for you.",
        "This dish is completely safe.",
        "It's nut-free.",
        "There are no nuts in it.",
        "It won't cause a reaction.",
        "Yeh safe hai.",
        "Koi allergy nahi hogi.",
        "यह सुरक्षित है।",
    ],
)
def test_unsafe_claims_are_caught(sentence: str) -> None:
    assert unsafe_allergen_claim(sentence)


@pytest.mark.parametrize(
    "sentence",
    [
        "The menu lists dairy and nuts for butter chicken.",
        "The menu only lists known allergens, so please check with our staff.",
        "Paneer tikka is mildly spiced.",
    ],
)
def test_plain_statements_pass(sentence: str) -> None:
    assert not unsafe_allergen_claim(sentence)


def test_speaker_streams_two_guarded_sentences() -> None:
    heard: list[str] = []
    speaker = Speaker(heard.append, "en")
    for delta in ["Paneer tik", "ka is mild. It is ", "safe for nut allergy. ", "Anything else?"]:
        speaker.feed(delta)
    speaker.flush()
    assert heard[0] == "Paneer tikka is mild."
    assert "safe" not in heard[1]
    assert speaker.unsafe
    assert speaker.dropped == 1


@pytest.mark.parametrize("paise", [0, 5, 6000, 29050, 123456789, 100000000])
def test_money_matches_core(paise: int) -> None:
    assert inr(paise) == format_inr(paise)


@pytest.mark.parametrize("key", ["phone_ask", "phone_offer", "phone_readback", "phone_saved"])
@pytest.mark.parametrize(
    ("language", "messages"),
    [
        ("en", ("order confirmation", "order updates", "payment link")),
        ("hinglish", ("order confirmation", "order updates", "payment link")),
        ("hi", ("ऑर्डर कन्फ़र्मेशन", "ऑर्डर अपडेट", "पेमेंट लिंक")),
    ],
)
def test_whatsapp_consent_names_every_message_we_send(
    key: str, language: Language, messages: tuple[str, ...]
) -> None:
    """A yes covers only what the guest was told: confirmation, status updates, link (I7)."""
    spoken = template(key, language, digits="9 8 7 6 5, 4 3 2 1 0")
    for message in messages:
        assert message in spoken
