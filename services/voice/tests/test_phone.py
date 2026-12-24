"""Phone calls (P15) through a provider that speaks Exotel's protocol.

Failure mode guarded against: a phone call that gets around what holds for a call from
the page (recording notice first, spending limit, no number in the logs), or audio that is
misread and turns into noise for the speech engine.
"""

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from exotel_testkit import CALLER, KEY, TOKEN, PhoneCall, basic
from voice_testkit import serve, settings
from websockets.exceptions import InvalidStatus

from orderbol_voice.audio import silence, tone
from orderbol_voice.fakes import FakeAgent, FakeCall, FakeCalls, FakeStt, FakeTts, reply
from orderbol_voice.main import DEMO_CALL_S, TRY_AGAIN_LATER, UNSUPPORTED_DATA, create_app
from orderbol_voice.phone import AHEAD_MS, CHUNK_MS, Line, caller_number
from orderbol_voice.phone_audio import Upsampler, downsample, phone_pcm16
from orderbol_voice.vad import EnergyVad


def _app(
    tmp_path: Path,
    *,
    stt: FakeStt | None = None,
    agent: FakeAgent | None = None,
    calls: FakeCalls | None = None,
    **overrides: Any,
) -> Any:
    keys = {"phone_stream_key": KEY, "phone_stream_token": TOKEN}
    return create_app(
        settings(tmp_path, **{**keys, **overrides}),
        stt=stt or FakeStt(),
        tts=FakeTts(),
        agent=agent or FakeAgent(),
        calls=calls or FakeCalls(),
        vad=EnergyVad,
    )


def _only(calls: FakeCalls) -> FakeCall:
    [call] = calls.calls.values()
    return call


def _files(folder: Path) -> list[Path]:
    return list(folder.iterdir())


def _said_by(calls: FakeCalls, role: str) -> list[str]:
    return [text for call in calls.calls.values() for r, text in call.turns if r == role]


@pytest.mark.parametrize(("rate", "mulaw"), [(8000, False), (8000, True), (16000, False)])
async def test_a_caller_orders_like_a_guest_of_the_page(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rate: int, mulaw: bool
) -> None:
    calls, stt = FakeCalls(), FakeStt(["do butter naan"])
    agent = FakeAgent([reply("Do butter naan add kiye.")])
    app = _app(tmp_path, stt=stt, agent=agent, calls=calls)
    async with serve(app) as base, PhoneCall.dial(base, rate=rate, mulaw=mulaw) as phone:
        await phone.until(lambda: len(_said_by(calls, "assistant")) == 1)  # the greeting
        assert _only(calls).consent
        before = phone.received_ms()
        await phone.speak(400, 900)
        await phone.until(lambda: len(_said_by(calls, "assistant")) == 2)
        assert phone.received_ms() - before == pytest.approx(5 * 120, abs=20)  # five words
        await phone.send("stop", stream_sid="stream-1", stop={"reason": "callended"})
        await phone.until(lambda: _only(calls).ended is not None)
    call = _only(calls)
    about = (call.pipeline, call.channel, call.table_number, call.line)
    assert about == ("A", "takeaway", None, "phone")
    assert _said_by(calls, "guest") == ["do butter naan"]
    assert stt.audio_ms[0] >= 400  # nothing of the words was lost on the way
    assert agent.caller_phone == CALLER
    assert call.ended is not None
    assert call.ended["outcome"] == "hangup"
    logged = capsys.readouterr().out
    assert "call ended" in logged
    assert CALLER[2:] not in logged + str(call)


async def test_who_hangs_up_during_the_notice_is_not_recorded(tmp_path: Path) -> None:
    calls, stt = FakeCalls(), FakeStt(["ek chai"])
    app = _app(tmp_path, stt=stt, calls=calls)
    async with serve(app) as base:
        async with PhoneCall.dial(base, playing=False) as phone:
            await phone.until(lambda: len(phone.queue) > 6)
            await phone.play(marks=3)
            await phone.speak(600, 900)
            await asyncio.sleep(0.3)
        await phone.until(lambda: _only(calls).ended is not None)
    call = _only(calls)
    assert call.consent is False
    assert call.turns == []
    assert stt.audio_ms == []
    assert _files(tmp_path) == []


async def test_talking_over_a_reply_cuts_it_to_what_the_caller_heard(tmp_path: Path) -> None:
    calls = FakeCalls()
    stt = FakeStt(["do butter naan", "ek lassi bhi"])
    agent = FakeAgent([reply("Do butter naan add kiye.", "Aur kuch chahiye aapko?")])
    app = _app(tmp_path, stt=stt, agent=agent, calls=calls)
    async with serve(app) as base, PhoneCall.dial(base) as phone:
        await phone.until(lambda: len(_said_by(calls, "assistant")) == 1)
        phone.playing = False
        await phone.speak()
        # 600 ms (7 marks) and 480 ms: the caller hears the first and 220 ms of the second
        await phone.until(lambda: sum(kind == "mark" for kind, _ in phone.queue) >= 10)
        await phone.play(marks=7 + 3)
        await phone.speak(400, 0)
        await asyncio.wait_for(phone.cleared.wait(), 5)
        await phone.until(lambda: len(agent.heard_calls) == 1)
        await asyncio.sleep(0.2)
        assert phone.log[-1] == ("clear", None)  # and nothing after it
        phone.playing = True
        await phone.say(silence(900))
        await phone.until(lambda: len(agent.received) == 2)
    assert agent.heard_calls[0][1] == "Do butter naan add kiye. Aur"
    assert [text for _, text in agent.received] == ["do butter naan", "ek lassi bhi"]
    assert _only(calls).marks[0]["truncated"] is True


async def test_the_provider_never_gets_much_more_than_it_has_played(tmp_path: Path) -> None:
    async with serve(_app(tmp_path)) as base, PhoneCall.dial(base, playing=False) as phone:
        await phone.until(lambda: phone.received_ms() >= AHEAD_MS)
        await asyncio.sleep(0.2)
        assert phone.received_ms() < AHEAD_MS + CHUNK_MS  # the notice is longer than that
        await phone.play(marks=4)
        await phone.until(lambda: phone.received_ms() >= AHEAD_MS + 300)
        sizes = {len(value) for kind, value in phone.log if kind == "media"}
        assert sizes == {320, 1600}  # one frame, to learn when it starts; then 100 ms


@pytest.mark.parametrize(
    "headers",
    [{}, basic(token="guessed-token-of-some-length"), basic(key=""), {"Authorization": "Basic"}],
)
async def test_only_the_provider_can_open_the_line(tmp_path: Path, headers: dict[str, str]) -> None:
    calls = FakeCalls()
    async with serve(_app(tmp_path, calls=calls)) as base:
        with pytest.raises(InvalidStatus) as refused:
            async with PhoneCall.dial(base, headers=headers):
                pass
    assert refused.value.response.status_code == 403
    assert calls.calls == {}


@pytest.mark.parametrize("missing", ["key", "token"])
async def test_without_both_secrets_there_is_no_line(tmp_path: Path, missing: str) -> None:
    async with serve(_app(tmp_path, **{f"phone_stream_{missing}": ""})) as base:
        for headers in (basic(), basic(**{missing: ""})):
            with pytest.raises(InvalidStatus):
                async with PhoneCall.dial(base, headers=headers):
                    pass


async def _closed_with(base: str, **dial: Any) -> int | None:
    async with PhoneCall.dial(base, **dial) as phone:
        await phone.until(phone.closed.is_set)
        return phone.ws.close_code


async def test_audio_of_another_format_ends_the_call_instead_of_being_guessed_at(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = FakeCalls()
    async with serve(_app(tmp_path, calls=calls)) as base:
        assert await _closed_with(base, rate=24000) == UNSUPPORTED_DATA
        # 8-bit samples on a line that says 16 kHz
        assert await _closed_with(base, rate=16000, mulaw=True) == UNSUPPORTED_DATA
    assert calls.calls == {}
    assert capsys.readouterr().out.count("phone line not understood") == 2


@pytest.mark.parametrize(
    "shown", ["+919876501234", "919876501234", "09876501234", "9876501234", "+91 98765-01234"]
)
def test_an_indian_number_is_known_however_it_is_written(shown: str) -> None:
    assert caller_number(shown) == CALLER


@pytest.mark.parametrize(
    "shown",
    ["+6591234567", "+449876501234", "+14155551234", "6591234567890", "", "anonymous", "1234"],
)
def test_a_foreign_number_never_becomes_somebody_elses_indian_one(shown: str) -> None:
    """Messages about the order would go to a stranger."""
    assert caller_number(shown) is None


async def test_a_withheld_number_is_no_reason_to_refuse_the_call(tmp_path: Path) -> None:
    calls, agent = FakeCalls(), FakeAgent()
    app = _app(tmp_path, stt=FakeStt(["namaste"]), agent=agent, calls=calls)
    async with serve(app) as base, PhoneCall.dial(base, caller="anonymous") as phone:
        await phone.until(lambda: len(_said_by(calls, "assistant")) == 1)
        await phone.speak()
        await phone.until(lambda: len(agent.received) == 1)
    assert agent.caller_phone is None


async def test_the_public_demo_pays_for_phone_calls_from_one_invite(tmp_path: Path) -> None:
    calls = FakeCalls()
    calls.invites = {"ABCD-EFGH-JKMN": 1}
    async with serve(_app(tmp_path / "a", calls=calls, demo_mode=True)) as base:
        assert await _closed_with(base) == TRY_AGAIN_LATER  # no code is configured
    code = {"demo_mode": True, "phone_invite_code": "ABCD-EFGH-JKMN", "call_max_seconds": 900}
    app = _app(tmp_path / "b", calls=calls, **code)
    async with serve(app) as base:
        async with PhoneCall.dial(base) as phone:
            await phone.until(lambda: len(calls.calls) == 1)
            assert app.state.deps.limits.max_call_s == DEMO_CALL_S
        assert await _closed_with(base) == TRY_AGAIN_LATER  # the budget is used up
    assert len(calls.calls) == 1
    assert calls.passes == set()


async def test_a_full_service_takes_no_further_calls(tmp_path: Path) -> None:
    calls = FakeCalls()
    app = _app(tmp_path, calls=calls, voice_max_sessions=1)
    async with serve(app) as base, PhoneCall.dial(base) as first:
        await first.until(lambda: len(calls.calls) == 1)
        assert await _closed_with(base) == TRY_AGAIN_LATER


# ---------- sound ----------


def _samples(pcm: bytes) -> np.ndarray[Any, np.dtype[np.int16]]:
    return np.frombuffer(pcm, dtype="<i2").astype(np.int16)


def _share_at(samples: np.ndarray[Any, Any], hz: float, rate: int) -> float:
    """How much of the sound is at this pitch, 0 to 1."""
    spectrum = np.abs(np.fft.rfft(samples.astype(np.float64) * np.hanning(len(samples)))) ** 2
    at = round(hz * len(samples) / rate)
    return float(spectrum[at - 3 : at + 4].sum() / spectrum.sum())


def test_audio_in_pieces_sounds_like_audio_in_one() -> None:
    whole = _samples(tone(500, freq=1000.0))
    line = downsample(whole)
    assert len(line) == len(whole) // 2
    in_one = Upsampler().feed(line)
    pieces = Upsampler()
    in_pieces = np.concatenate([pieces.feed(line[i : i + 160]) for i in range(0, len(line), 160)])
    assert np.array_equal(in_one, in_pieces)
    assert len(in_one) == len(whole)
    assert _share_at(in_one, 1000, 16000) > 0.99  # and no mirror image at 7 kHz


def test_what_a_phone_cannot_carry_does_not_come_back_as_another_tone() -> None:
    high = _samples(tone(500, freq=6000.0))
    line = downsample(high)
    assert np.abs(line[50:-50]).max() < 0.01 * np.abs(high).max()


def test_segments_are_sent_in_whole_frames() -> None:
    assert len(Line("s", 8000, mulaw=False).encode(tone(130))) == 7 * 320
    assert len(Line("s", 8000, mulaw=True).encode(tone(130))) == 7 * 160
    assert len(Line("s", 16000, mulaw=False).encode(tone(130))) == 7 * 640
    assert CALLER not in repr(Line("s", 8000, mulaw=False, caller=CALLER))


@pytest.mark.parametrize("samples", [0, 1, 7, 159, 16001])
def test_a_clip_keeps_its_length_on_the_phone(samples: int) -> None:
    pcm = tone(1100)[: samples * 2]
    assert len(phone_pcm16(pcm)) == samples * 2
