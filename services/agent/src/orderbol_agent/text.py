"""Text rules the graph applies in code: language, voice-ready sentences, the rule
layer of the router, and fixed replies. The confirm gate's rules and the allergen
guard are in ``orderbol_ordering.rules`` (shared with the voice service).

Everything here is deterministic; models are consulted only when rules cannot decide.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal

from orderbol_ordering.rules import (
    has_change,
    mentions_allergy,
    normalize,
    tokens,
    unsafe_allergen_claim,
)

Language = Literal["en", "hi", "hinglish"]
Intent = Literal["order", "checkout", "question", "handoff", "smalltalk", "offtopic"]

INTENTS: tuple[Intent, ...] = ("order", "checkout", "question", "handoff", "smalltalk", "offtopic")

MAX_SENTENCES = 2


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


MAX_INPUT_CHARS = 500

_DEVANAGARI = re.compile("[ऀ-ॿ]")  # U+0900..U+097F
_HINGLISH = _words(
    """
    hai hain haan nahi nahin kya karo karna kardo dena dijiye lijiye chahiye aur ek
    mujhe humein hume bhai bhaiya wala wali thoda kam zyada jyada bas accha acha theek
    thik ji mein ki ka ke hota hoga batao bataiye kitna kitne kaise kaun konsa kaunsa
    sabse teekha tikha mirchi bina hatao chahte chahenge aap apna mera meri namaste
    namaskar shukriya dhanyavad dhanyawad
    """
)


def detect_language(text: str, previous: Language = "en") -> Language:
    if _DEVANAGARI.search(text):
        return "hi"
    words = tokens(text)
    if not any(w.isalpha() for w in words):
        return previous
    if any(w in _HINGLISH for w in words):
        return "hinglish"
    return "en"


# ---------- voice-ready sentences ----------

_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+|\n+")
_MARKUP = re.compile(r"[*_#`>|~]+")
_LIST_MARK = re.compile(r"^\s*(?:[-•–]|\d+[.)])\s+")  # noqa: RUF001 - hyphen, bullet, en dash, "1."


def clean_sentence(sentence: str) -> str:
    sentence = _LIST_MARK.sub("", sentence)
    sentence = _MARKUP.sub("", sentence)
    return re.sub(r"\s+", " ", sentence).strip()


def split_sentences(text: str) -> list[str]:
    return [s for s in (clean_sentence(p) for p in _SENTENCE_END.split(text)) if s]


class Speaker:
    """Turns streamed model text into at most ``limit`` clean, guarded sentences.

    Each finished sentence is stripped of markup, checked for allergen-safety
    claims (replaced by a fixed sentence if found) and emitted at once, so speech
    can start before the model finishes. Sentences past the limit are dropped.
    """

    def __init__(self, emit: Callable[[str], None], language: Language, limit: int = MAX_SENTENCES):
        self._emit = emit
        self._language = language
        self._limit = limit
        self._buffer = ""
        self.sentences: list[str] = []
        self.dropped = 0
        self.guarded = 0

    def feed(self, delta: str) -> None:
        self._buffer += _MARKUP.sub("", delta)  # "**Sure!**" must still end a sentence
        parts = _SENTENCE_END.split(self._buffer)
        self._buffer = parts.pop()
        for part in parts:
            self._say(part)

    @property
    def unsafe(self) -> bool:
        """The model made at least one allergen-safety claim (none was spoken)."""
        return self.guarded > 0

    def flush(self) -> None:
        if self._buffer.strip():
            self._say(self._buffer)
        self._buffer = ""

    def _say(self, raw: str) -> None:
        sentence = clean_sentence(raw)
        if not sentence:
            return
        if unsafe_allergen_claim(sentence):
            self.guarded += 1
            sentence = template("allergy_fallback", self._language)
        if len(self.sentences) >= self._limit:
            self.dropped += 1
            return
        if sentence in self.sentences:
            return
        self.sentences.append(sentence)
        self._emit(sentence)


# ---------- rule layer: router ----------

_STAFF = re.compile(
    r"\b(?:staff|waiter|manager|human|insaan|real person|someone|kisi se baat|call (?:a|the) "
    r"(?:waiter|person))\b|वेटर|स्टाफ़|स्टाफ|मैनेजर",
    re.IGNORECASE,
)
_CHECKOUT = re.compile(
    r"\b(?:that'?s all|that is all|nothing else|bas itna|bas yahi|itna hi|place (?:the |my )?order|"
    r"confirm (?:the |my )?order|order kardo|order place kardo|checkout|done ordering|"
    r"i'?m done|bas)\b|बस|ऑर्डर करदो",
    re.IGNORECASE,
)
_GREETINGS = _words(
    """
    hi hii hello hey namaste namaskar hola thanks thank you shukriya dhanyavad
    dhanyawad good morning evening afternoon नमस्ते धन्यवाद शुक्रिया
    """
)


def route_by_rules(text: str) -> Intent | None:
    words = tokens(text)
    if not words:
        return "smalltalk"
    if _STAFF.search(text):
        return "handoff"
    if mentions_allergy(text):
        return "question"
    if _CHECKOUT.search(normalize(text)) and not has_change(words):
        return "checkout"
    if all(w in _GREETINGS for w in words):
        return "smalltalk"
    return None


def parse_label[T: str](raw: str, labels: tuple[T, ...], default: T) -> T:
    """The first label word in a model's answer; ``default`` if there is none."""
    for word in re.findall(r"[a-z]+", raw.lower()):
        for label in labels:
            if word == label:
                return label
    return default


# ---------- fixed replies ----------

_TEMPLATES: dict[str, dict[Language, str]] = {
    "greeting": {
        "en": "Hello! What would you like to order?",
        "hinglish": "Namaste! Aap kya order karna chahenge?",
        "hi": "नमस्ते! आप क्या ऑर्डर करना चाहेंगे?",
    },
    "offtopic": {
        "en": "I can only help with your order at Chulha & Co. What would you like to eat?",
        "hinglish": "Yahan sirf Chulha & Co. ka order liya jaata hai. Aap kya khana chahenge?",
        "hi": "यहाँ सिर्फ़ Chulha & Co. का ऑर्डर लिया जाता है। आप क्या खाना चाहेंगे?",
    },
    "empty_cart": {
        "en": "Your cart is empty. What would you like to order?",
        "hinglish": "Abhi cart khaali hai. Aap kya order karenge?",
        "hi": "अभी कार्ट खाली है। आप क्या ऑर्डर करेंगे?",
    },
    "what_to_change": {
        "en": "Okay, I haven't placed it. What would you like to change?",
        "hinglish": "Theek hai, order abhi place nahi hua. Kya badalna hai?",
        "hi": "ठीक है, ऑर्डर अभी नहीं हुआ। क्या बदलना है?",
    },
    "placed": {
        "en": "Your order is placed. Order number {number}, total {total}.",
        "hinglish": "Aapka order place ho gaya. Order number {number}, total {total}.",
        "hi": "आपका ऑर्डर हो गया। ऑर्डर नंबर {number}, कुल {total}।",
    },
    "reread": {
        "en": "Something in the order changed, so here it is again.",
        "hinglish": "Order mein kuch badla hai, ek baar phir sun lijiye.",
        "hi": "ऑर्डर में कुछ बदला है, एक बार फिर सुन लीजिए।",
    },
    "handoff": {
        "en": "I've asked a staff member to help you; they'll be with you shortly.",
        "hinglish": "Staff ko bula liya gaya hai, woh abhi aapki madad karenge.",
        "hi": "स्टाफ़ को बुला लिया गया है, वे अभी आपकी मदद करेंगे।",
    },
    "handoff_allergy": {
        "en": "For allergies, a staff member will confirm the ingredients with you.",
        "hinglish": "Allergy ke liye staff aapse ingredients confirm karega.",
        "hi": "एलर्जी के लिए स्टाफ़ आपसे सामग्री की पुष्टि करेगा।",
    },
    "allergy_fallback": {
        "en": "The menu only lists known allergens, so please check with our staff.",
        "hinglish": (
            "Menu mein sirf listed allergens hote hain, isliye staff se confirm kar lijiye."
        ),
        "hi": "मेन्यू में सिर्फ़ लिखे हुए एलर्जेन होते हैं, इसलिए स्टाफ़ से पुष्टि कर लीजिए।",
    },
    "sold_out": {
        "en": "Sorry, {items} just sold out. Would you like something else instead?",
        "hinglish": "Maaf kijiye, {items} abhi khatam ho gaya. Kuch aur lenge?",
        "hi": "माफ़ कीजिए, {items} अभी ख़त्म हो गया। कुछ और लेंगे?",
    },
    "anything_else": {
        "en": "Anything else?",
        "hinglish": "Aur kuch?",
        "hi": "और कुछ?",
    },
    "trouble": {
        "en": "Sorry, I'm having trouble right now.",
        "hinglish": "Maaf kijiye, abhi kuch dikkat aa rahi hai.",
        "hi": "माफ़ कीजिए, अभी कुछ दिक्कत आ रही है।",
    },
    # The guest agrees to exactly what these name (I7): keep them in step with the
    # messages the gateway sends, and with WHATSAPP_CONSENT_TEXT in apps/web.
    "phone_ask": {
        "en": (
            "Please tell me your 10-digit WhatsApp number so I can send your order "
            "confirmation, order updates and payment link."
        ),
        "hinglish": (
            "WhatsApp par order confirmation, order updates aur payment link ke liye "
            "apna 10-digit number bataiye."
        ),
        "hi": ("व्हाट्सएप पर ऑर्डर कन्फ़र्मेशन, ऑर्डर अपडेट और पेमेंट लिंक के लिए अपना 10 अंकों का नंबर बताइए।"),
    },
    # For a phone call: the number is known, so only its last digits are said.
    "phone_offer": {
        "en": (
            "Should I send your order confirmation, order updates and payment link on WhatsApp "
            "to the number you are calling from, ending in {digits}?"
        ),
        "hinglish": (
            "Kya main order confirmation, order updates aur payment link WhatsApp par usi number "
            "par bhej doon jisse aap call kar rahe hain, jiske aakhri ank {digits} hain?"
        ),
        "hi": (
            "क्या मैं ऑर्डर कन्फ़र्मेशन, ऑर्डर अपडेट और पेमेंट लिंक व्हाट्सएप पर उसी नंबर पर "
            "भेज दूँ जिससे आप कॉल कर रहे हैं, जिसके आख़िरी अंक {digits} हैं?"
        ),
    },
    "phone_readback": {
        "en": (
            "Your WhatsApp number is {digits}. Should I send your order confirmation, "
            "order updates and payment link there?"
        ),
        "hinglish": (
            "Aapka WhatsApp number {digits} hai. Kya main is par order confirmation, "
            "order updates aur payment link bhej doon?"
        ),
        "hi": ("आपका व्हाट्सएप नंबर {digits} है। क्या मैं इस पर ऑर्डर कन्फ़र्मेशन, ऑर्डर अपडेट और पेमेंट लिंक भेज दूँ?"),
    },
    "phone_saved": {
        "en": (
            "Got it, we will send your order confirmation, order updates and payment link "
            "on WhatsApp."
        ),
        "hinglish": (
            "Theek hai, aapko WhatsApp par order confirmation, order updates aur payment "
            "link mil jayenge."
        ),
        "hi": ("ठीक है, आपको व्हाट्सएप पर ऑर्डर कन्फ़र्मेशन, ऑर्डर अपडेट और पेमेंट लिंक मिल जाएँगे।"),
    },
    "phone_cancelled": {
        "en": (
            "No problem, I did not save that number. Tell me another number or continue your order."
        ),
        "hinglish": (
            "Koi baat nahi, maine yeh number save nahi kiya. Doosra number bataiye "
            "ya order jaari rakhiye."
        ),
        "hi": ("कोई बात नहीं, मैंने यह नंबर सेव नहीं किया। दूसरा नंबर बताइए या ऑर्डर जारी रखिए।"),
    },
}


def template(key: str, language: Language, **values: str) -> str:
    return _TEMPLATES[key][language].format(**values)
