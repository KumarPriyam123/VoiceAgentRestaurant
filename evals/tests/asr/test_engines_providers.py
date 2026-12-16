"""ElevenLabs, Deepgram and Groq adapters against faked transports: no network."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from asr_testkit import tone, vocab
from pydantic import SecretStr, ValidationError

from orderbol_evals.asr.audio import wav_bytes
from orderbol_evals.asr.config import (
    DeepgramConfig,
    ElevenLabsConfig,
    GroqConfig,
    load_engines,
)
from orderbol_evals.asr.engines import build_engine, data_use_problems
from orderbol_evals.asr.engines.base import Clip, EngineError, Paced, Pacer, RetryPolicy
from orderbol_evals.asr.engines.remote import (
    DEEPGRAM_KEYTERM_TOKENS,
    DEEPGRAM_URL,
    ELEVENLABS_URL,
    GROQ_URL,
    DeepgramEngine,
    ElevenLabsEngine,
    GroqEngine,
    deepgram_keyterm_tokens,
    deepgram_menu_words,
)
from orderbol_evals.settings import Settings

KEY = SecretStr("test-key-0123456789abcdef")
MENU = ["paneer tikka", "dal makhani", "butter naan"]
Handler = Callable[[httpx2.Request], httpx2.Response]


def engine_cfg(engine_id: str) -> Any:
    return next(e for e in load_engines().engines if e.id == engine_id)


@pytest.fixture
def clip(tmp_path: Path) -> Clip:
    path = tmp_path / "p001.wav"
    path.write_bytes(wav_bytes(tone(1.0)))
    return Clip("S01-p001", path, 1000)


def capture(response: httpx2.Response) -> tuple[list[httpx2.Request], httpx2.MockTransport]:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        request.read()
        seen.append(request)
        return response

    return seen, httpx2.MockTransport(handler)


def one_try() -> RetryPolicy:
    return RetryPolicy(attempts=1, sleep=lambda s: None)


# ---------- ElevenLabs ----------


def test_elevenlabs_request_fields(clip: Clip) -> None:
    seen, transport = capture(httpx2.Response(200, json={"text": "do dal makhani"}))
    cfg = engine_cfg("elevenlabs-scribe-v3")
    assert isinstance(cfg, ElevenLabsConfig)
    engine = ElevenLabsEngine(cfg, KEY, keyterms=MENU, transport=transport)
    engine.warm_up()
    assert engine.transcribe(clip) == "do dal makhani"
    engine.close()
    (request,) = seen
    assert str(request.url) == ELEVENLABS_URL
    assert request.headers["xi-api-key"] == KEY.get_secret_value()
    body = request.content
    for name, value in [
        ("model_id", "scribe_v3"),
        ("language_code", "hi"),
        ("tag_audio_events", "false"),
        ("timestamps_granularity", "none"),
        ("numbers_format", "digits"),
    ]:
        assert f'name="{name}"\r\n\r\n{value}\r\n'.encode() in body
    # one form field per secondary language, as the API requires
    assert body.count(b'name="secondary_language_codes"') == len(cfg.secondary_language_codes)
    assert b'name="keyterms"' not in body  # plain variant ignores the menu
    assert b'name="file"; filename="p001.wav"' in body
    assert engine.describe()["keyterms"] == 0


def test_elevenlabs_menu_hints_send_one_field_per_keyterm(clip: Clip) -> None:
    seen, transport = capture(httpx2.Response(200, json={"text": "x"}))
    engine = ElevenLabsEngine(
        engine_cfg("elevenlabs-scribe-v3-menu-hints"), KEY, keyterms=MENU, transport=transport
    )
    engine.warm_up()
    engine.transcribe(clip)
    body = seen[0].content
    assert body.count(b'name="keyterms"') == len(MENU)
    assert b"dal makhani" in body
    assert engine.describe()["keyterms"] == len(MENU)


@pytest.mark.parametrize(
    "term",
    ["x" * 51, "one two three four five six", "paneer [tikka]", "a\\b"],
    ids=["too-long", "too-many-words", "bracket", "backslash"],
)
def test_elevenlabs_rejects_keyterms_the_api_refuses(term: str) -> None:
    with pytest.raises(ValueError, match="keyterm"):
        ElevenLabsEngine(engine_cfg("elevenlabs-scribe-v3-menu-hints"), KEY, keyterms=[term])


def test_elevenlabs_error_detail_is_reported_without_the_key(clip: Clip) -> None:
    _, transport = capture(
        httpx2.Response(422, json={"detail": {"status": "invalid", "message": "bad language"}})
    )
    engine = ElevenLabsEngine(
        engine_cfg("elevenlabs-scribe-v3"), KEY, transport=transport, retry=one_try()
    )
    engine.warm_up()
    with pytest.raises(EngineError, match="HTTP 422: bad language") as err:
        engine.transcribe(clip)
    assert KEY.get_secret_value() not in str(err.value)


def test_elevenlabs_missing_key_is_named() -> None:
    with pytest.raises(EngineError, match="ELEVENLABS_API_KEY"):
        ElevenLabsEngine(engine_cfg("elevenlabs-scribe-v3"), None).warm_up()


# ---------- Deepgram ----------


def deepgram_reply(transcript: str) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "metadata": {"request_id": "r1"},
            "results": {"channels": [{"alternatives": [{"transcript": transcript}]}]},
        },
    )


def test_deepgram_sends_raw_wav_and_query_options(clip: Clip) -> None:
    seen, transport = capture(deepgram_reply("ek paneer tikka"))
    cfg = engine_cfg("deepgram-nova3-multi-menu-hints")
    assert isinstance(cfg, DeepgramConfig)
    engine = DeepgramEngine(cfg, KEY, keyterms=MENU, transport=transport)
    engine.warm_up()
    assert engine.transcribe(clip) == "ek paneer tikka"
    (request,) = seen
    assert str(request.url).split("?")[0] == DEEPGRAM_URL
    assert request.headers["authorization"] == f"Token {KEY.get_secret_value()}"
    assert request.headers["content-type"] == "audio/wav"
    assert request.content == clip.read()
    params = request.url.params
    assert params["model"] == "nova-3"
    assert params["language"] == "multi"
    assert params.get_list("language_hint") == ["hi", "en"]
    assert params.get_list("keyterm") == MENU  # repeated, never comma-joined
    assert params["mip_opt_out"] == "true"


@pytest.mark.parametrize("engine_id", ["deepgram-nova3-multi", "deepgram-nova3-hi"])
def test_every_deepgram_request_opts_out_of_training(clip: Clip, engine_id: str) -> None:
    seen, transport = capture(deepgram_reply("x"))
    engine = DeepgramEngine(engine_cfg(engine_id), KEY, keyterms=MENU, transport=transport)
    engine.warm_up()
    engine.transcribe(clip)
    params = seen[0].url.params
    assert params["mip_opt_out"] == "true"
    assert params.get_list("keyterm") == []  # no menu hints on these variants
    assert engine.describe()["mip_opt_out"] is True


def test_deepgram_monolingual_sends_no_language_hints(clip: Clip) -> None:
    seen, transport = capture(deepgram_reply("x"))
    engine = DeepgramEngine(engine_cfg("deepgram-nova3-hi"), KEY, transport=transport)
    engine.warm_up()
    engine.transcribe(clip)
    assert seen[0].url.params["language"] == "hi"
    assert seen[0].url.params.get_list("language_hint") == []


def test_deepgram_hints_need_multi() -> None:
    with pytest.raises(ValidationError, match="language_hints only apply"):
        DeepgramConfig(
            kind="deepgram",
            id="dg",
            model="nova-3",
            language="hi",
            language_hints=["en"],
            price="deepgram-nova3-mono",
        )


@pytest.mark.parametrize(
    "body",
    [{"results": {"channels": []}}, {"results": {"channels": [{"alternatives": [{}]}]}}, {}],
    ids=["no-channels", "no-transcript", "empty"],
)
def test_deepgram_malformed_response_is_an_error(clip: Clip, body: dict[str, Any]) -> None:
    _, transport = capture(httpx2.Response(200, json=body))
    engine = DeepgramEngine(engine_cfg("deepgram-nova3-multi"), KEY, transport=transport)
    engine.warm_up()
    with pytest.raises(EngineError, match="no transcript"):
        engine.transcribe(clip)


def test_deepgram_error_message_is_reported(clip: Clip) -> None:
    _, transport = capture(
        httpx2.Response(400, json={"err_code": "INVALID_QUERY_PARAMETER", "err_msg": "bad hint"})
    )
    engine = DeepgramEngine(
        engine_cfg("deepgram-nova3-multi"), KEY, transport=transport, retry=one_try()
    )
    engine.warm_up()
    with pytest.raises(EngineError, match="HTTP 400: bad hint"):
        engine.transcribe(clip)


def test_deepgram_rejects_keyterms_with_separators() -> None:
    # the API would treat "a,b" as one literal term and silently boost nothing
    with pytest.raises(ValueError, match="separator"):
        DeepgramEngine(engine_cfg("deepgram-nova3-multi-menu-hints"), KEY, keyterms=["a,b"])


def terms_of(count: int, chars: int) -> list[str]:
    """`count` terms with `chars` characters in total."""
    base, extra = divmod(chars, count)
    return ["x" * (base + (i < extra)) for i in range(count)]


@pytest.mark.parametrize(
    ("count", "chars"),
    [(57, 720), (81, 422), (80, 428), (82, 415)],
    ids=["57-names", "81-words", "80-longest-words", "82-shortest-words"],
)
def test_keyterm_estimate_refuses_every_list_deepgram_refused(count: int, chars: int) -> None:
    # sizes of the lists the live API refused with "Keyterm limit exceeded" (2026-12-08)
    assert deepgram_keyterm_tokens(terms_of(count, chars)) > DEEPGRAM_KEYTERM_TOKENS


def test_whole_dish_names_are_refused_before_any_request() -> None:
    # the bug the live test found: all 77 dish names went out and every request got HTTP 400
    names = [item.roman for item in vocab().items]
    with pytest.raises(ValueError, match="over Deepgram's 500"):
        DeepgramEngine(engine_cfg("deepgram-nova3-multi-menu-hints"), KEY, keyterms=names)


def test_menu_hints_engine_sends_distinct_menu_words_within_the_cap(clip: Clip) -> None:
    cfg = engine_cfg("deepgram-nova3-multi-menu-hints")
    settings = Settings(deepgram_api_key=KEY)
    engine = build_engine(cfg, settings, vocab(), Path("unused"))
    assert isinstance(engine, DeepgramEngine)
    terms = engine.params()
    words = [v for k, v in terms if k == "keyterm"]
    menu_words = {w for item in vocab().items for w in item.roman.split()}
    assert len(words) == len(set(words)) == len(menu_words) - len(cfg.keyterm_skip)
    assert {"makhani", "paneer", "biryani", "jamun"} <= set(words)
    assert not set(cfg.keyterm_skip) & set(words)
    assert deepgram_keyterm_tokens(words) <= DEEPGRAM_KEYTERM_TOKENS


def test_menu_words_keep_first_seen_order_and_drop_skipped() -> None:
    words = deepgram_menu_words(["dal makhani", "dal tadka", "butter naan"], ["butter"])
    assert words == ["dal", "makhani", "tadka", "naan"]


def test_menu_words_skip_list_typo_is_an_error() -> None:
    with pytest.raises(ValueError, match="not in any dish name: buter"):
        deepgram_menu_words(["butter naan"], ["buter"])


def test_keyterm_skip_needs_menu_words() -> None:
    with pytest.raises(ValidationError, match="keyterm_skip only applies"):
        DeepgramConfig(
            kind="deepgram",
            id="dg",
            model="nova-3",
            language="multi",
            keyterm_skip=["butter"],
            price="deepgram-nova3-multi",
        )


# ---------- Groq ----------


def test_groq_request_fields(clip: Clip) -> None:
    seen, transport = capture(httpx2.Response(200, json={"text": "teen chai"}))
    cfg = engine_cfg("groq-whisper-large-v3")
    assert isinstance(cfg, GroqConfig)
    engine = GroqEngine(cfg, KEY, transport=transport, pacer=Pacer(60_000))
    engine.warm_up()
    assert engine.transcribe(clip) == "teen chai"
    (request,) = seen
    assert str(request.url) == GROQ_URL
    assert request.headers["authorization"] == f"Bearer {KEY.get_secret_value()}"
    body = request.content
    for name, value in [
        ("model", "whisper-large-v3"),
        ("language", "hi"),
        ("response_format", "json"),
        ("temperature", "0"),
    ]:
        assert f'name="{name}"\r\n\r\n{value}\r\n'.encode() in body
    assert b'name="file"; filename="p001.wav"' in body
    assert isinstance(engine, Paced)


def test_groq_waits_its_turn_through_the_pacer() -> None:
    calls: list[str] = []

    class SpyPacer(Pacer):
        def wait(self) -> None:
            calls.append("wait")

    engine = GroqEngine(engine_cfg("groq-whisper-large-v3"), KEY, pacer=SpyPacer(20))
    engine.wait_turn()
    assert calls == ["wait"]


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 6))
        self.now += seconds


def test_pacer_spaces_calls_by_the_rate_limit() -> None:
    t = FakeTime()
    pacer = Pacer(20, clock=t.clock, sleep=t.sleep)  # one call every 3 s
    pacer.wait()  # first call goes at once
    t.now += 1.0  # the request took 1 s
    pacer.wait()
    t.now += 5.0  # a slow request: already past the interval
    pacer.wait()
    assert t.slept == [2.0]


def test_pacer_needs_a_positive_rate() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        Pacer(0)


# ---------- consent and provider data use ----------


def test_real_audio_is_refused_for_elevenlabs_until_training_is_switched_off() -> None:
    configs = load_engines().engines
    eleven = [c for c in configs if isinstance(c, ElevenLabsConfig)]
    others = [c for c in configs if not isinstance(c, ElevenLabsConfig)]
    default = Settings(elevenlabs_training_opt_out="")
    (problem,) = data_use_problems(configs, {"real", "synthetic"}, default)
    assert all(c.id in problem for c in eleven)
    assert "ELEVENLABS_TRAINING_OPT_OUT=true" in problem
    assert data_use_problems(configs, {"synthetic"}, default) == []
    assert data_use_problems(others, {"real"}, default) == []
    opted_out = Settings(elevenlabs_training_opt_out="true")
    assert data_use_problems(configs, {"real"}, opted_out) == []
