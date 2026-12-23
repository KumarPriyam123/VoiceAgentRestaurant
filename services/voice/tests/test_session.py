"""Calls over a real WebSocket with fake engines: consent before storage (I7),
barge-in, latency marks, limits."""

import asyncio
import wave
from pathlib import Path
from typing import Any

import pytest
from voice_testkit import Guest, frames, serve, settings
from websockets.exceptions import ConnectionClosed, InvalidStatus

from orderbol_voice.audio import FRAME_BYTES, tone
from orderbol_voice.base import CallLimits
from orderbol_voice.costs import pipeline_a
from orderbol_voice.endpoint import EndpointConfig
from orderbol_voice.fakes import FakeAgent, FakeCalls, FakeStt, FakeTts, reply
from orderbol_voice.main import create_app
from orderbol_voice.session import FRAME_QUEUE, CallSession, SessionDeps
from orderbol_voice.storage import RecordingStore
from orderbol_voice.vad import EnergyVad


def _app(
    tmp_path: Path,
    *,
    stt: FakeStt | None = None,
    tts: FakeTts | None = None,
    agent: FakeAgent | None = None,
    calls: FakeCalls | None = None,
    **overrides: Any,
) -> Any:
    return create_app(
        settings(tmp_path, **overrides),
        stt=stt or FakeStt(),
        tts=tts or FakeTts(),
        agent=agent or FakeAgent(),
        calls=calls or FakeCalls(),
        vad=EnergyVad,
    )


async def test_nothing_is_stored_before_the_recording_notice_has_played(tmp_path: Path) -> None:
    calls, stt = FakeCalls(), FakeStt(["ek masala chai"])
    async with serve(_app(tmp_path, stt=stt, calls=calls)) as base, Guest.call(base) as guest:
        session = await guest.until("session")
        call_id = session["call_id"]
        notice = await guest.until("audio", kind="notice")
        assert notice["seq"] == 0
        assert "record" in notice["text"]
        # The guest talks over the notice: none of it may be heard, sent or kept.
        await guest.speak(600, 900)
        await asyncio.sleep(0.3)
        assert stt.audio_ms == []
        assert calls.calls[call_id].consent is False
        assert calls.calls[call_id].turns == []
        assert not (tmp_path / call_id).exists()
        assert not [e for e in guest.events if e["type"] in ("speech", "transcript")]

        await guest.played(0)
        await guest.until("consent")
        assert calls.calls[call_id].consent is True
        assert (tmp_path / call_id).is_dir()
        greeting = await guest.until("audio", kind="reply")
        await guest.played(greeting["seq"])
        await guest.speak(500, 800)
        assert (await guest.until("transcript"))["text"] == "ek masala chai"
        await guest.send({"type": "end"})
        ended = await guest.until("ended")
    assert ended == {"type": "ended", "reason": "guest", "outcome": "no_order"}
    call = calls.calls[call_id]
    assert call.turns[0] == ("system", "Recording notice played.")
    assert ("guest", "ek masala chai") in call.turns
    assert call.ended is not None
    assert call.ended["recording_path"] == call_id
    with wave.open(str(tmp_path / call_id / "guest.wav"), "rb") as w:
        guest_ms = w.getnframes() / 16
    assert 1200 <= guest_ms <= 1400  # only the speech after the notice: 500 + 800 ms
    assert (tmp_path / call_id / "assistant.wav").is_file()


async def test_a_notice_stopped_early_ends_the_call_without_consent(tmp_path: Path) -> None:
    calls = FakeCalls()
    async with serve(_app(tmp_path, calls=calls)) as base, Guest.call(base) as guest:
        call_id = (await guest.until("session"))["call_id"]
        notice = await guest.until("audio", kind="notice")
        await guest.played(0, "stopped", notice["duration_ms"] / 3)
        ended = await guest.until("ended")
    assert ended["reason"] == "hangup"
    assert calls.calls[call_id].consent is False
    ended_with = dict(calls.calls[call_id].ended or {})
    usage = ended_with.pop("usage")
    assert ended_with == {
        "outcome": "hangup",
        "cart_id": None,
        "recording_path": None,
        "cost_estimate_paise": None,  # the fake engines have no price
    }
    used = {line["item"]: line["quantity"] for line in usage["lines"]}
    assert used["speech_to_text"] == 0  # nothing the guest said was sent anywhere
    assert used["text_to_speech"] > 0  # the notice itself
    assert not (tmp_path / call_id).exists()


async def test_barge_in_stops_playback_and_cuts_the_reply_to_what_was_played(
    tmp_path: Path,
) -> None:
    agent = FakeAgent([reply("Do butter naan add kiye.", "Aur kuch chahiye aapko?")])
    calls = FakeCalls()
    stt = FakeStt(["do butter naan", "ek lassi bhi"])
    app = _app(tmp_path, stt=stt, agent=agent, calls=calls)
    async with serve(app) as base, Guest.call(base) as guest:
        await guest.consent()
        call_id = guest.events[0]["call_id"]
        await guest.speak()
        first = await guest.until("audio", kind="reply")
        second = await guest.until("audio", kind="reply")
        assert first["turn"] == second["turn"] == 1
        await guest.played(first["seq"])
        await guest.played(second["seq"], "started")
        # The guest talks while the second sentence is playing.
        await guest.speak(400, 0)
        stop = await guest.until("stop_audio")
        assert stop == {"type": "stop_audio", "turn": 1}
        await guest.played(second["seq"], "stopped", second["duration_ms"] / 2)
        marks = await guest.until("marks", turn=1)
        assert marks["truncated"] is True
        assert marks["heard"] == "Do butter naan add kiye. Aur kuch"
        assert agent.heard_calls == [(f"call:{call_id}", "Do butter naan add kiye. Aur kuch")]
        # The guest's new words are the next turn, sent after the cut.
        await guest.speak(0, 800)
        assert (await guest.until("transcript"))["text"] == "ek lassi bhi"
        await guest.send({"type": "end"})
        await guest.until("ended")
    assert [t for _, t in agent.received] == ["do butter naan", "ek lassi bhi"]
    assert ("assistant", "Do butter naan add kiye. Aur kuch") in calls.calls[call_id].turns
    assert calls.calls[call_id].marks[0]["truncated"] is True


async def test_unspoken_sentences_are_cut_from_the_agents_memory(tmp_path: Path) -> None:
    agent = FakeAgent([reply("Aapka order: do butter naan.", "Total 120 rupaye. Order karun?")])
    tts = FakeTts(fail_on="Total")
    app = _app(tmp_path, tts=tts, agent=agent, stt=FakeStt(["bas"]))
    async with serve(app) as base, Guest.call(base) as guest:
        await guest.consent()
        await guest.speak()
        spoken = await guest.until("audio", kind="reply")
        await guest.played(spoken["seq"])
        marks = await guest.until("marks", turn=1)
        await guest.send({"type": "end"})
    assert marks["heard"] == "Aapka order: do butter naan."
    assert agent.heard_calls[0][1] == "Aapka order: do butter naan."


async def test_a_turn_reports_every_latency_mark_and_the_order(tmp_path: Path) -> None:
    cart = {
        "id": "8c5bb0e8-7c71-4a4f-9d55-1b7e2f9a7c11",
        "version": 3,
        "lines": [],
        "total_paise": 25200,
    }
    agent = FakeAgent(
        [
            reply(
                "Order place ho gaya, number 12.",
                placed={"order_number": "CC-261206-012", "cart_version": 3, "total_paise": 25200},
                llm={"model": "gpt-6.2-sol", "input_tokens": 3000, "output_tokens": 200},
            )
        ]
    )
    original = agent.stream_turn

    async def with_cart(*args: Any, **kwargs: Any) -> Any:
        async for event in original(*args, **kwargs):
            if event["type"] == "done":
                event = {**event, "cart": cart, "stage": "placed"}
            yield event

    agent.stream_turn = with_cart  # type: ignore[method-assign]
    calls = FakeCalls()
    stt, tts = FakeStt(["haan"]), FakeTts()
    stt.name, tts.name = "sarvam-saaras-v4-codemix", "sarvam-bulbul-v4-flash"
    app = _app(tmp_path, agent=agent, calls=calls, stt=stt, tts=tts)
    async with serve(app) as base, Guest.call(base) as guest:
        await guest.consent()
        call_id = guest.events[0]["call_id"]
        await guest.speak()
        audio = await guest.until("audio", kind="reply")
        placed = await guest.until("order_placed")
        assert placed["order_number"] == "CC-261206-012"
        await guest.played(audio["seq"])
        marks = await guest.until("marks", turn=1)
        await guest.send({"type": "end"})
        ended = await guest.until("ended")
    names = ["speech_end", "stt_final", "llm_first_text", "tts_first_audio", "first_audio_played"]
    assert list(marks["marks"]) == names
    values = [marks["marks"][n] for n in names]
    assert values == sorted(values)
    assert marks["truncated"] is False
    assert ended["outcome"] == "placed"
    cost = pipeline_a(
        stt=stt.name,
        stt_ms=stt.audio_ms[0],
        tts=tts.name,
        tts_chars=sum(map(len, tts.texts)),
        llm={"gpt-6.2-sol": (3000, 200)},
    )
    assert cost.paise is not None
    assert calls.calls[call_id].ended == {
        "outcome": "placed",
        "cart_id": cart["id"],
        "recording_path": call_id,
        "cost_estimate_paise": cost.paise,
        "usage": cost.usage(),
    }
    assert set(calls.calls[call_id].marks[0]) == {"turn", "truncated", *names}


async def test_calls_end_when_idle_or_too_long(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with serve(app) as base:
        app.state.deps.limits = CallLimits(max_call_s=60, idle_s=0.6, retention_days=30)
        async with Guest.call(base) as guest:
            await guest.consent()
            assert (await guest.until("ended", wait_s=3))["reason"] == "idle"
        app.state.deps.limits = CallLimits(max_call_s=1.0, idle_s=60, retention_days=30)
        async with Guest.call(base) as guest:
            await guest.consent()
            assert (await guest.until("ended", wait_s=3))["reason"] == "max_length"


async def test_calls_from_other_origins_or_beyond_the_cap_are_refused(tmp_path: Path) -> None:
    async with serve(_app(tmp_path, voice_max_sessions=1)) as base:
        with pytest.raises(InvalidStatus):
            async with Guest.call(base, origin="https://evil.example"):
                pass
        async with Guest.call(base) as first:
            await first.until("session")
            async with Guest.call(base) as second:
                with pytest.raises(ConnectionClosed) as closed:
                    await second.recv()
            assert closed.value.rcvd is not None
            assert closed.value.rcvd.code == 1013


async def test_without_engines_the_service_refuses_calls(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path), agent=FakeAgent(), calls=FakeCalls(), vad=EnergyVad)
    async with serve(app) as base, Guest.call(base) as guest:
        with pytest.raises(ConnectionClosed) as closed:
            await guest.recv()
    assert closed.value.rcvd is not None
    assert closed.value.rcvd.code == 1013


class _SilentSocket:
    async def send_json(self, message: Any) -> None:
        pass


async def test_audio_beyond_the_frame_queue_drops_the_oldest(tmp_path: Path) -> None:
    deps = SessionDeps(
        stt=FakeStt(),
        tts=FakeTts(),
        agent=FakeAgent(),
        calls=FakeCalls(),
        vad=EnergyVad,
        recordings=RecordingStore(tmp_path),
        endpoint=EndpointConfig(),
        limits=CallLimits(max_call_s=60, idle_s=60, retention_days=30),
    )
    session = CallSession(_SilentSocket(), deps, channel="takeaway", table_number=None)  # type: ignore[arg-type]
    session._consented = True
    chunks = frames(tone(20 * (FRAME_QUEUE + 50)))
    for chunk in chunks:
        await session._on_audio(chunk)
    assert session._frames.qsize() == FRAME_QUEUE
    assert session.stats["dropped_overflow"] == 50
    assert session._frames.get_nowait() == chunks[50]
    await session._on_audio(b"\x00" * (FRAME_BYTES * 9))  # too big for one message
    assert session.stats["frames"] == FRAME_QUEUE + 50


async def test_a_call_is_one_trace_without_what_was_said(
    tmp_path: Path, exported_spans: Any
) -> None:
    agent = FakeAgent([reply("Ek masala chai likh liya.")])
    app = _app(tmp_path, stt=FakeStt(["mera number 98765 43210"]), agent=agent)
    async with serve(app) as base, Guest.call(base) as guest:
        await guest.consent()
        call_id = guest.events[0]["call_id"]
        await guest.speak()
        spoken = await guest.until("audio", kind="reply")
        await guest.played(spoken["seq"])
        await guest.until("marks", turn=1)
        await guest.send({"type": "end"})
        await guest.until("ended")

    [turn] = exported_spans.named("turn")
    [heard] = exported_spans.named("speech-to-text")
    assert heard.parent.span_id == turn.context.span_id
    assert len(exported_spans.named("text-to-speech")) >= 2  # the notice and the reply
    [whole] = [s for s in exported_spans.spans if "langfuse.trace.name" in s.attributes]
    assert whole.attributes["end_reason"] == "guest"
    assert {s.context.trace_id for s in exported_spans.spans} == {whole.context.trace_id}
    assert all(s.attributes["call_id"] == call_id for s in exported_spans.spans)
    everything = exported_spans.text().lower()
    for word in ("43210", "mera number", "masala"):
        assert word not in everything, word
