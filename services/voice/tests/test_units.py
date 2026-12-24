import base64
import json
import os
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import numpy as np
import pytest
from voice_testkit import settings

from orderbol_voice.audio import AudioFormatError, pcm_of_wav, silence, tone, wav_bytes
from orderbol_voice.clients import HttpAgent, HttpCalls, ServiceError
from orderbol_voice.costs import STT_INR_PER_MIN
from orderbol_voice.endpoint import EndpointConfig, Endpointer, SpeechEnded, SpeechStarted
from orderbol_voice.engines import (
    ElevenLabsStt,
    EngineError,
    LocalStt,
    SarvamStt,
    SarvamTts,
    valid_keyterms,
)
from orderbol_voice.fakes import FakeAgent, FakeCalls
from orderbol_voice.heard import Segment, heard_text
from orderbol_voice.main import build_stt
from orderbol_voice.recording import Recording
from orderbol_voice.retention import run_retention
from orderbol_voice.storage import RecordingStore, folder_name
from orderbol_voice.vad import WINDOW_BYTES, EnergyVad, git_blob_sha1, silero_is_valid


def test_heard_text_keeps_whole_played_sentences_and_words_of_the_cut_one() -> None:
    segs = [
        Segment("Do butter naan add kiye.", 1000, 1000),
        Segment("Aur kuch chahiye aapko?", 1000, 600),
        Segment("Total 120 rupaye.", 800, 0),
    ]
    assert heard_text(segs) == "Do butter naan add kiye. Aur kuch"
    assert heard_text([Segment("Ek do teen", 1000, 990)]) == "Ek do teen"
    assert heard_text([Segment("Ek do teen", 1000, 100)]) == ""
    assert heard_text([]) == ""


def test_wav_round_trip_and_format_checks() -> None:
    pcm = tone(100)
    assert pcm_of_wav(wav_bytes(pcm)) == pcm
    with pytest.raises(AudioFormatError):
        pcm_of_wav(b"not a wav")


def _windows(pcm: bytes) -> list[bytes]:
    return [pcm[i : i + WINDOW_BYTES] for i in range(0, len(pcm) - WINDOW_BYTES + 1, WINDOW_BYTES)]


def _run(pcm: bytes, config: EndpointConfig) -> list[object]:
    vad, ep = EnergyVad(), Endpointer(config)
    return [e for w in _windows(pcm) for e in ep.feed(w, vad.probability(w))]


def test_endpointer_finds_one_utterance_with_its_pre_roll() -> None:
    config = EndpointConfig(min_speech_ms=200, silence_ms=600, pre_roll_ms=300)
    events = _run(silence(1000) + tone(800) + silence(900), config)
    assert isinstance(events[0], SpeechStarted)
    assert isinstance(events[1], SpeechEnded)
    assert len(events) == 2
    end = events[1]
    assert not end.cut
    # speech + pre-roll + the silence that ended it
    assert 1600 <= len(end.audio) / 32 <= 1800


def test_short_noise_is_not_speech_and_long_speech_is_cut() -> None:
    assert _run(silence(300) + tone(100) + silence(1000), EndpointConfig()) == []
    events = _run(tone(2500), EndpointConfig(max_utterance_ms=1000))
    ends = [e for e in events if isinstance(e, SpeechEnded)]
    assert ends
    assert ends[0].cut


def test_silero_model_is_checked_by_its_git_blob_id() -> None:
    assert git_blob_sha1(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"  # git's empty blob
    assert not silero_is_valid(b"x" * 10)


def test_keyterms_follow_the_providers_rules() -> None:
    names = ["Butter Naan", "Butter Naan", "A [special] dish", "one two three four five six", ""]
    assert valid_keyterms(names) == ["Butter Naan"]


async def test_elevenlabs_request_and_response() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["xi-api-key"]
        seen["body"] = request.read()
        return httpx2.Response(200, json={"text": " do butter naan "})

    stt = ElevenLabsStt("k", ["Butter Naan"], transport=httpx2.MockTransport(handler))
    assert await stt.transcribe(tone(100)) == "do butter naan"
    await stt.aclose()
    body = seen["body"]
    assert isinstance(body, bytes)
    assert seen["url"] == "https://api.elevenlabs.io/v1/speech-to-text"
    for field in (
        b"scribe_v3",
        b'name="keyterms"',
        b"Butter Naan",
        b'name="secondary_language_codes"',
    ):
        assert field in body


async def test_engine_failures_are_engine_errors() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"detail": "bad key"})

    stt = SarvamStt("k", transport=httpx2.MockTransport(refuse))
    with pytest.raises(EngineError):
        await stt.transcribe(tone(50))
    await stt.aclose()


async def test_own_model_runs_beside_the_event_loop(tmp_path: Path) -> None:
    loop_thread = threading.get_ident()

    class Whisper:
        def transcribe(self, audio: Any, **options: Any) -> tuple[Any, None]:
            assert threading.get_ident() != loop_thread
            assert audio.dtype == np.float32
            assert len(audio) == 800
            assert options["language"] == "hi"
            if not audio.any():
                raise RuntimeError("the library gave up")
            return (SimpleNamespace(text=t) for t in (" दो बटर नान", " देना ")), None

    (tmp_path / "model.bin").write_bytes(b"weights")
    stt = LocalStt(tmp_path, load=lambda folder: Whisper())
    assert await stt.transcribe(tone(50)) == "दो बटर नान देना"
    with pytest.raises(EngineError, match="local stt"):
        await stt.transcribe(silence(50))
    await stt.aclose()


def test_own_model_is_reported_as_missing_until_it_is_trained(tmp_path: Path) -> None:
    configured = settings(tmp_path, voice_stt="local", voice_model_dir=str(tmp_path))
    stt, problem = build_stt(configured, [])
    assert stt is None
    assert "no speech model in" in problem
    assert STT_INR_PER_MIN[LocalStt.name] == 0  # a call with it still has a known cost


async def test_sarvam_tts_returns_pcm() -> None:
    pcm = tone(200)

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.read())
        assert body["model"] == "bulbul:v4-flash"
        assert body["speech_sample_rate"] == 16000
        assert body["speaker"] == "shubh_enhi_ads"
        return httpx2.Response(200, json={"audios": [base64.b64encode(wav_bytes(pcm)).decode()]})

    tts = SarvamTts("k", "shubh_enhi_ads", transport=httpx2.MockTransport(handler))
    assert await tts.synthesize("Ek masala chai.") == pcm
    assert await tts.synthesize("  ") == b""
    with pytest.raises(EngineError, match="longer than"):
        await tts.synthesize("x" * 2501)  # never cut: cut words would count as spoken
    await tts.aclose()


async def test_clients_turn_network_errors_into_service_errors() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down")

    calls = HttpCalls("http://core", "t", transport=httpx2.MockTransport(down))
    agent = HttpAgent("http://agent", "t", transport=httpx2.MockTransport(down))
    with pytest.raises(ServiceError):
        await calls.dish_names()
    with pytest.raises(ServiceError):
        await agent.heard("call:x", "hi")
    with pytest.raises(ServiceError):
        async for _ in agent.stream_turn("call:x", "hi", channel="takeaway", table_number=None):
            pass
    await calls.aclose()
    await agent.aclose()


async def test_agent_stream_parses_server_sent_events() -> None:
    sse = (
        'event: text\ndata: {"text": "Ek chai."}\n\n'
        'event: done\ndata: {"reply": "Ek chai.", "stage": "ordering"}\n\n'
    )

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/internal/turn/stream"
        return httpx2.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    agent = HttpAgent("http://agent", "t", transport=httpx2.MockTransport(handler))
    events = [
        e async for e in agent.stream_turn("call:x", "chai", channel="dine_in", table_number=2)
    ]
    await agent.aclose()
    assert events == [
        {"type": "text", "text": "Ek chai."},
        {"type": "done", "reply": "Ek chai.", "stage": "ordering"},
    ]


async def test_recording_writes_both_tracks_as_wav(tmp_path: Path) -> None:
    rec = await Recording.open(tmp_path, "call-1")
    await rec.write("guest", tone(500))
    await rec.write("assistant", tone(300))
    await rec.close()
    assert pcm_of_wav((tmp_path / "call-1" / "guest.wav").read_bytes()) == tone(500)
    assert not list((tmp_path / "call-1").glob("*.pcm"))


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


async def test_retention_deletes_what_core_expired_and_old_folders(tmp_path: Path) -> None:
    expired, old, fresh = (str(uuid.uuid4()) for _ in range(3))
    for name in (expired, old, fresh, "not-a-call"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "guest.wav").write_bytes(b"x")
    month_ago = time.time() - 31 * 86_400
    os.utime(tmp_path / old, (month_ago, month_ago))
    os.utime(tmp_path / "not-a-call", (month_ago, month_ago))

    class Expired(FakeCalls):
        async def retention(self) -> list[str]:
            return [f"{expired}/guest.wav", "../escape"]

    result = await run_retention(Expired(), FakeAgent(), RecordingStore(tmp_path), 30)
    assert result == {
        "calls_deleted": 2,
        "recordings_deleted": 1,
        "folders_swept": 1,
        "conversations_deleted": 0,
    }
    assert _names(tmp_path) == sorted([fresh, "not-a-call"])  # only call folders are touched
    assert await RecordingStore(tmp_path / "missing").sweep(30) == 0


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "..",
        "/",
        "\\",
        "/x",
        "\\x",
        "../x",
        "..\\x",
        "./x",
        "C:",
        "C:/x",
        "C:\\x",
        "//host/x",
    ],
)
def test_a_path_that_does_not_start_with_a_call_folder_names_none(path: str) -> None:
    # Strings only: nothing here may ever reach a delete (RETRO, P13).
    assert folder_name(path) is None


def test_the_call_folder_of_a_stored_path() -> None:
    call_id = str(uuid.uuid4())
    assert folder_name(call_id) == folder_name(f"{call_id}/guest.wav") == call_id


def test_a_store_refuses_a_folder_that_is_not_directly_under_its_root(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path / "recordings")
    for name in (".", "..", "a/b"):
        with pytest.raises(ValueError, match="not a call folder"):
            store._folder(name)
