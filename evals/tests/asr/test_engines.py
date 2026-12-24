"""Engine adapters against faked transports and models: no network, no weights."""

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import numpy as np
import pytest
from asr_testkit import tone
from pydantic import SecretStr, ValidationError

from orderbol_evals.asr.audio import require_dataset_format, sha256_bytes, wav_bytes
from orderbol_evals.asr.config import (
    FasterWhisperConfig,
    OpenAIConfig,
    SarvamConfig,
    load_engines,
    load_synthetic,
)
from orderbol_evals.asr.engines import missing_keys
from orderbol_evals.asr.engines.base import CallStats, Clip, EngineError, RetryPolicy
from orderbol_evals.asr.engines.local import FasterWhisperEngine, download, model_dir
from orderbol_evals.asr.engines.remote import OPENAI_URL, SARVAM_URL, OpenAIEngine, SarvamEngine
from orderbol_evals.asr.tts import SARVAM_TTS_URL, SarvamTts
from orderbol_evals.settings import Settings

KEY = SecretStr("sk-test-0123456789abcdef")
Handler = Callable[[httpx2.Request], httpx2.Response]


def engine_cfg(engine_id: str) -> Any:
    return next(e for e in load_engines().engines if e.id == engine_id)


@pytest.fixture
def clip(tmp_path: Path) -> Clip:
    path = tmp_path / "p001.wav"
    path.write_bytes(wav_bytes(tone(1.0)))
    return Clip("S01-p001", path, 1000)


def no_sleep() -> tuple[RetryPolicy, list[float]]:
    slept: list[float] = []
    return RetryPolicy(attempts=3, base_delay_s=1, sleep=slept.append), slept


def multipart_fields(request: httpx2.Request) -> bytes:
    return request.read()


# ---------- OpenAI ----------


def test_openai_request_fields(clip: Clip) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"text": "ek paneer tikka"})

    cfg = engine_cfg("openai-gpt-transcribe-menu-hints")
    assert isinstance(cfg, OpenAIConfig)
    engine = OpenAIEngine(
        cfg, KEY, keywords=["paneer tikka", "dal makhani"], transport=httpx2.MockTransport(handler)
    )
    engine.warm_up()
    assert engine.transcribe(clip) == "ek paneer tikka"
    engine.close()
    (request,) = seen
    assert str(request.url) == OPENAI_URL
    assert request.headers["authorization"] == f"Bearer {KEY.get_secret_value()}"
    body = multipart_fields(request)
    assert b'name="model"' in body
    assert cfg.model.encode() in body
    assert body.count(b'name="languages[]"') == len(cfg.languages)
    assert body.count(b'name="keywords[]"') == 2
    assert b'name="response_format"' in body
    assert b"json" in body
    assert b'name="file"; filename="p001.wav"' in body
    assert engine.describe()["keywords"] == 2


def test_openai_without_menu_hints_sends_no_keywords(clip: Clip) -> None:
    bodies: list[bytes] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(request.read())
        return httpx2.Response(200, json={"text": "x"})

    cfg = engine_cfg("openai-gpt-transcribe")
    engine = OpenAIEngine(cfg, KEY, keywords=["ignored"], transport=httpx2.MockTransport(handler))
    engine.warm_up()
    engine.transcribe(clip)
    assert b"keywords[]" not in bodies[0]


def test_retries_transient_errors_then_succeeds(clip: Clip) -> None:
    statuses = iter([429, 503, 200])

    def handler(request: httpx2.Request) -> httpx2.Response:
        status = next(statuses)
        if status == 200:
            return httpx2.Response(200, json={"text": "ok"})
        return httpx2.Response(
            status, headers={"retry-after": "2"} if status == 429 else {}, json={}
        )

    retry, slept = no_sleep()
    engine = OpenAIEngine(
        engine_cfg("openai-gpt-transcribe"),
        KEY,
        transport=httpx2.MockTransport(handler),
        retry=retry,
    )
    engine.warm_up()
    assert engine.transcribe(clip) == "ok"
    assert slept == [2.0, 2.0]  # Retry-After honoured, then backoff 1 * 2**1


@pytest.mark.parametrize(
    ("header", "delay"),
    [("-1", 1.0), ("NaN", 1.0), ("inf", 1.0), ("unknown", 1.0), ("0", 0.0), ("60", 20.0)],
)
def test_retry_after_uses_a_bounded_nonnegative_delay(
    clip: Clip, header: str, delay: float
) -> None:
    replies = iter(
        [
            httpx2.Response(429, headers={"Retry-After": header}),
            httpx2.Response(200, json={"text": "ok"}),
        ]
    )
    retry, slept = no_sleep()
    engine = OpenAIEngine(
        engine_cfg("openai-gpt-transcribe"),
        KEY,
        transport=httpx2.MockTransport(lambda request: next(replies)),
        retry=retry,
    )
    engine.warm_up()
    try:
        assert engine.transcribe(clip) == "ok"
        assert slept == [delay]
    finally:
        engine.close()


def test_call_stats_time_only_the_attempt_that_succeeded(clip: Clip) -> None:
    """Failed attempts and Retry-After waits stay out of the request time."""
    now = 0.0

    def clock() -> float:
        return now

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    replies = iter(
        [
            (0.05, httpx2.Response(429, headers={"retry-after": "3"}, json={})),
            (0.3, httpx2.Response(200, json={"text": "ok"})),
        ]
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal now
        took, response = next(replies)
        now += took
        return response

    engine = OpenAIEngine(
        engine_cfg("openai-gpt-transcribe"),
        KEY,
        transport=httpx2.MockTransport(handler),
        retry=RetryPolicy(attempts=3, sleep=sleep, clock=clock),
    )
    engine.warm_up()
    assert engine.last_call is None
    assert engine.transcribe(clip) == "ok"
    assert engine.last_call == CallStats(attempts=2, request_ms=300.0)
    assert now == pytest.approx(3.35)  # the call took 3.35 s; 0.3 s of it was the answer


def test_client_errors_fail_without_retry_and_without_the_key(clip: Clip) -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(400, json={"error": {"message": "Invalid file format."}})

    retry, slept = no_sleep()
    engine = OpenAIEngine(
        engine_cfg("openai-gpt-transcribe"),
        KEY,
        transport=httpx2.MockTransport(handler),
        retry=retry,
    )
    engine.warm_up()
    with pytest.raises(EngineError) as err:
        engine.transcribe(clip)
    assert calls == 1
    assert slept == []
    assert "HTTP 400: Invalid file format." in str(err.value)
    assert KEY.get_secret_value() not in str(err.value)


def test_transport_errors_are_retried_then_reported(clip: Clip) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("boom")

    retry, slept = no_sleep()
    engine = OpenAIEngine(
        engine_cfg("openai-gpt-transcribe"),
        KEY,
        transport=httpx2.MockTransport(handler),
        retry=retry,
    )
    engine.warm_up()
    with pytest.raises(EngineError, match="ConnectError"):
        engine.transcribe(clip)
    assert len(slept) == 2


def test_missing_key_is_named(clip: Clip) -> None:
    engine = OpenAIEngine(engine_cfg("openai-gpt-transcribe"), None)
    with pytest.raises(EngineError, match="OPENAI_API_KEY"):
        engine.warm_up()


def test_keywords_with_forbidden_characters_are_rejected() -> None:
    with pytest.raises(ValueError, match="rejects"):
        OpenAIEngine(engine_cfg("openai-gpt-transcribe-menu-hints"), KEY, keywords=["a<b"])


# ---------- Sarvam ----------


@pytest.mark.parametrize("engine_id", ["sarvam-saaras-v4-codemix", "sarvam-saaras-v4-translit"])
def test_sarvam_request_fields(clip: Clip, engine_id: str) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, json={"request_id": "r1", "transcript": "ek chai", "language_code": "hi-IN"}
        )

    cfg = engine_cfg(engine_id)
    assert isinstance(cfg, SarvamConfig)
    engine = SarvamEngine(cfg, KEY, transport=httpx2.MockTransport(handler))
    engine.warm_up()
    assert engine.transcribe(clip) == "ek chai"
    (request,) = seen
    assert str(request.url) == SARVAM_URL
    assert request.headers["api-subscription-key"] == KEY.get_secret_value()
    body = request.read()
    for name, value in [
        ("model", cfg.model),
        ("mode", cfg.mode),
        ("language_code", cfg.language_code),
    ]:
        assert f'name="{name}"'.encode() in body
        assert value.encode() in body


def test_sarvam_response_without_transcript_is_an_error(clip: Clip) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"detail": "nothing"})

    engine = SarvamEngine(
        engine_cfg("sarvam-saaras-v4-codemix"), KEY, transport=httpx2.MockTransport(handler)
    )
    engine.warm_up()
    with pytest.raises(EngineError, match="no transcript"):
        engine.transcribe(clip)


def test_missing_keys_for_chosen_engines() -> None:
    configs = load_engines().engines
    none = Settings(
        openai_api_key="",
        sarvam_api_key="",
        elevenlabs_api_key="",
        deepgram_api_key="",
        groq_api_key="",
    )
    assert missing_keys(configs, none) == [
        "DEEPGRAM_API_KEY",
        "ELEVENLABS_API_KEY",
        "GROQ_API_KEY",
        "OPENAI_API_KEY",
        "SARVAM_API_KEY",
    ]
    local_only = [c for c in configs if isinstance(c, FasterWhisperConfig)]
    assert missing_keys(local_only, none) == []
    sarvam_only = [c for c in configs if isinstance(c, SarvamConfig)]
    assert missing_keys(sarvam_only, none) == ["SARVAM_API_KEY"]
    every = Settings(
        openai_api_key="x",
        sarvam_api_key="y",
        elevenlabs_api_key="z",
        deepgram_api_key="w",
        groq_api_key="v",
    )
    assert missing_keys(configs, every) == []


# ---------- Sarvam TTS ----------


def test_tts_request_and_audio(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []
    wav = wav_bytes(tone(0.5))

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.read()))
        assert request.headers["api-subscription-key"] == KEY.get_secret_value()
        return httpx2.Response(
            200, json={"audios": [base64.b64encode(wav).decode(), base64.b64encode(wav).decode()]}
        )

    cfg = load_synthetic()
    tts = SarvamTts(cfg, KEY, transport=httpx2.MockTransport(handler))
    out = tts.synthesize("एक चाय", cfg.voices[0])
    tts.close()
    assert require_dataset_format(out).duration_ms == 1000  # two chunks joined
    assert seen == [
        {
            "text": "एक चाय",
            "language_code": cfg.language_code,
            "speaker": cfg.voices[0],
            "model": cfg.model,
            "speech_sample_rate": 16000,
            "output_audio_codec": "wav",
        }
    ]
    assert str(SARVAM_TTS_URL).startswith("https://api.sarvam.ai/")


def test_tts_rejects_audio_in_the_wrong_format() -> None:
    wrong = wav_bytes(tone(0.2), sample_rate=22050)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"audios": [base64.b64encode(wrong).decode()]})

    tts = SarvamTts(load_synthetic(), KEY, transport=httpx2.MockTransport(handler))
    with pytest.raises(EngineError, match="unexpected audio"):
        tts.synthesize("x", "v")


# ---------- faster-whisper ----------


class FakeSegment:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, dict[str, Any]]] = []

    def transcribe(self, audio: Any, **kwargs: Any) -> tuple[Any, Any]:
        self.calls.append((audio, kwargs))
        return iter([FakeSegment(" ek paneer "), FakeSegment(" tikka ")]), None


def test_faster_whisper_needs_downloaded_weights(tmp_path: Path, clip: Clip) -> None:
    cfg = engine_cfg("fw-small")
    engine = FasterWhisperEngine(cfg, tmp_path, factory=lambda c, p: FakeModel())
    with pytest.raises(EngineError, match=r"scripts/asr\.sh models"):
        engine.warm_up()


def test_faster_whisper_transcribes_with_pinned_options(tmp_path: Path, clip: Clip) -> None:
    cfg = engine_cfg("fw-small")
    assert isinstance(cfg, FasterWhisperConfig)
    d = model_dir(tmp_path, cfg)
    d.mkdir(parents=True)
    (d / "model.bin").write_bytes(b"x")
    (d / "config.json").write_text("{}", encoding="utf-8")
    model = FakeModel()
    loaded: list[Path] = []

    def factory(c: FasterWhisperConfig, path: Path) -> FakeModel:
        loaded.append(path)
        return model

    engine = FasterWhisperEngine(cfg, tmp_path, factory=factory)
    engine.warm_up()
    assert engine.transcribe(clip) == "ek paneer tikka"
    assert loaded == [d]
    audio, kwargs = model.calls[0]
    assert isinstance(audio, np.ndarray)
    assert audio.dtype == np.float32
    assert audio.shape == (16000,)  # one second at 16 kHz
    assert 0.29 < float(np.abs(audio).max()) < 0.31  # tone() amplitude 0.3
    assert kwargs == {
        "language": cfg.language,
        "beam_size": cfg.beam_size,
        "condition_on_previous_text": False,
        "vad_filter": False,
    }
    assert engine.describe()["revision"] == cfg.revision


def test_faster_whisper_rejects_clips_in_the_wrong_format(tmp_path: Path) -> None:
    cfg = engine_cfg("fw-small")
    d = model_dir(tmp_path, cfg)
    d.mkdir(parents=True)
    (d / "model.bin").write_bytes(b"x")
    (d / "config.json").write_text("{}", encoding="utf-8")
    path = tmp_path / "x.wav"
    path.write_bytes(wav_bytes(tone(0.2), sample_rate=44100))
    engine = FasterWhisperEngine(cfg, tmp_path, factory=lambda c, p: FakeModel())
    engine.warm_up()
    with pytest.raises(EngineError, match="16000 Hz"):
        engine.transcribe(Clip("x", path, 200))


def test_own_model_is_named_by_the_checksum_of_its_weights(
    tmp_path: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("orderbol_evals.asr.engines.local.REPO_ROOT", tmp_path)
    cfg = engine_cfg("whisper-small-hinglish")
    assert model_dir(Path("elsewhere"), cfg) == tmp_path / "data/models/whisper-small-hinglish"
    untrained = FasterWhisperEngine(cfg, tmp_path, factory=lambda c, p: FakeModel())
    assert untrained.describe()["model_sha256"] is None
    with pytest.raises(EngineError, match=r"ml/asr/README\.md"):
        untrained.warm_up()
    with pytest.raises(EngineError, match="not downloaded"):
        download(tmp_path, cfg)

    seen = set()
    for weights in (b"first training", b"second training"):
        d = model_dir(tmp_path, cfg)
        d.mkdir(parents=True, exist_ok=True)
        (d / "model.bin").write_bytes(weights)
        (d / "config.json").write_text("{}", encoding="utf-8")
        engine = FasterWhisperEngine(cfg, tmp_path, factory=lambda c, p: FakeModel())
        engine.warm_up()
        assert engine.transcribe(clip) == "ek paneer tikka"
        assert engine.describe()["model_sha256"] == sha256_bytes(weights)
        seen.add(engine.describe()["model_sha256"])
    assert len(seen) == 2  # results of one training are never carried over to the next


@pytest.mark.parametrize(
    "place",
    [
        {},
        {"repo": "a/b"},
        {"repo": "a/b", "revision": "0" * 40, "path": "data/models/x"},
        {"path": "../outside"},
    ],
)
def test_weights_come_from_exactly_one_place(place: dict[str, str]) -> None:
    fixed = {"id": "x", "kind": "faster_whisper", "language": "hi", "compute_type": "int8"}
    with pytest.raises(ValidationError):
        FasterWhisperConfig.model_validate({**fixed, "beam_size": 5, "price": "local", **place})
