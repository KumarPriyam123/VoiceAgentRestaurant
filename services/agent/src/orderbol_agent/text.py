"""Text rules the graph applies in code: language, voice-ready sentences, the
allergen-claim guard, and the rule layer of the router and the confirm gate.

Everything here is deterministic. Models are consulted only when these rules
cannot decide, and a model can never turn a rule's "no" or "change" into "yes".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from typing import Literal

Language = Literal["en", "hi", "hinglish"]
Intent = Literal["order", "checkout", "question", "handoff", "smalltalk", "offtopic"]
Verdict = Literal["yes", "no", "change", "other"]

INTENTS: tuple[Intent, ...] = ("order", "checkout", "question", "handoff", "smalltalk", "offtopic")
VERDICTS: tuple[Verdict, ...] = ("yes", "no", "change", "other")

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


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"\b(kar|kr)\s+(do|dijiye|dena)\b", r"kardo", text)
    text = re.sub(r"कर\s+(दो|दीजिए|देना)", "करदो", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str) -> list[str]:
    return re.findall(r"[\wऀ-ॿ%']+", normalize(text))


def detect_language(text: str, previous: Language = "en") -> Language:
    if _DEVANAGARI.search(text):
        return "hi"
    words = tokens(text)
    if not any(w.isalpha() for w in words):
        return previous
    if any(w in _HINGLISH for w in words):
        return "hinglish"
    return "en"


# ---------- money ----------


def inr(paise: int) -> str:
    """``₹1,23,456.50`` style (Indian digit grouping); whole rupees drop the paise."""
    if paise < 0:
        return "-" + inr(-paise)
    rupees, rest = divmod(paise, 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    return f"₹{digits}" if rest == 0 else f"₹{digits}.{rest:02d}"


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


# ---------- allergen guard (I5) ----------

_UNSAFE_CLAIMS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:is|are|it'?s|that'?s|totally|completely|perfectly|100%)\s+(?:\w+\s+)?safe\b",
        r"\bsafe\s+(?:for|to)\b",
        r"\b(?:nut|peanut|gluten|dairy|lactose|egg|soy|sesame|allergen|allergy)[\s-]?free\b",
        r"\b(?:no|zero|without any)\s+(?:nuts?|peanuts?|gluten|dairy|allergens?)\b",
        r"\bwon'?t\s+(?:cause|trigger|give you)\b",
        r"\bsafe\s+(?:hai|hain|rahega|rahegi|hoga|hogi)\b",
        r"\b(?:koi|bilkul)\s+(?:allergy|problem|dikkat|reaction)\s+(?:nahi|nahin)\b",
        r"सुरक्षित\s+(?:है|हैं|रहेगा|रहेगी|होगा|होगी)",
        r"(?:कोई|बिल्कुल)\s+(?:एलर्जी|समस्या|दिक्कत)\s+नहीं",
    )
]

_ALLERGY = re.compile(
    r"allerg|anaphyla|epipen|celiac|coeliac|lactose|gluten|peanut|\bnuts?\b|shellfish|"
    r"m[uo]+ng\s?phal[iy]|moongfali|एलर्जी|मूंगफली",
    re.IGNORECASE,
)


def unsafe_allergen_claim(sentence: str) -> bool:
    return any(p.search(sentence) for p in _UNSAFE_CLAIMS)


def mentions_allergy(text: str) -> bool:
    return bool(_ALLERGY.search(text))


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


# ---------- rule layer: router and confirm gate ----------

_NUMBER_WORDS = _words(
    """
    one two three four five six seven eight nine ten couple half dozen ek teen char
    chaar paanch panch chhe chhah saat aath nau das aadha adha dedh एक दो तीन चार पांच
    पाँच छह सात आठ नौ दस आधा डेढ़
    """
)
_CHANGE_WORDS = _words(
    """
    add remove minus plus extra more less instead change replace without also another
    aur hatao hata nikalo kam zyada jyada badlo badal bina ek-aur और हटाओ हटा कम
    ज़्यादा ज्यादा बदलो बिना
    """
)
_YES_CORE = _words(
    """
    yes yeah yep yup ya haan han haa ha haanji ji jee ok okay okk theek thik sure
    confirm confirmed correct sahi bilkul kardo done perfect fine हाँ हां जी ठीक सही
    बिल्कुल करदो
    """
)
_YES_FILLER = _YES_CORE | _words(
    """
    hai please go ahead place it order that's thats right great now abhi bhai bhaiya
    sir ma'am madam है ऑर्डर अभी
    """
)
_NO_WORDS = _words(
    """
    no nope nah nahi nahin na mat ruko wait stop cancel hold नहीं ना रुको मत रुकिए
    """
)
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


def has_change(words: list[str]) -> bool:
    return any(w.isdigit() or w in _NUMBER_WORDS or w in _CHANGE_WORDS for w in words)


def gate_by_rules(text: str) -> Verdict | None:
    """The guest's reply to a read-back, by rule; ``None`` when only a model can tell."""
    words = tokens(text)
    if not words:
        return "other"
    if has_change(words):
        return "change"
    if any(w in _NO_WORDS for w in words):
        return "no"
    if all(w in _YES_FILLER for w in words) and any(w in _YES_CORE for w in words):
        return "yes"
    return None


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
}


def template(key: str, language: Language, **values: str) -> str:
    return _TEMPLATES[key][language].format(**values)
