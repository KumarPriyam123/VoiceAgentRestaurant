"""Load: 5 calls at once in real time, with the event loop's lag measured.

Guests stream 20 ms frames at real-time pace and play replies for their real
duration. Engines are fakes with network-like delays, so the loop does what it
does in production: VAD on every window, endpointing, recording, WebSocket I/O.
The test client shares the server's loop, so the lag measured is an upper bound.
Thresholds are recorded in docs/DECISIONS.md (P06).
"""

import asyncio
import json
from pathlib import Path

from voice_testkit import Guest, serve, settings

from orderbol_voice.fakes import FakeAgent, FakeCalls, FakeStt, FakeTts, reply
from orderbol_voice.main import build_vad, create_app

SESSIONS = 5
TURNS = 3
LAG_P99_MS = 50.0  # 2.5 audio frames; idle Windows timers alone reach about 28 ms
LAG_MAX_MS = 100.0
REPO = Path(__file__).resolve().parents[3]


async def _guest(base: str) -> list[dict[str, object]]:
    marks = []
    async with Guest.call(base) as guest:
        await guest.consent()
        for _ in range(TURNS):
            await guest.speak(800, 800, pace_s=0.02)
            while True:
                event = await guest.recv(10)
                if event["type"] == "audio":
                    await guest.send(
                        {
                            "type": "playback",
                            "seq": event["seq"],
                            "state": "started",
                            "played_ms": 0,
                        }
                    )
                    await asyncio.sleep(float(event["duration_ms"]) / 1000)  # type: ignore[arg-type]
                    await guest.played(event["seq"], "done")
                elif event["type"] == "marks":
                    marks.append(event)
                    break
        await guest.send({"type": "end"})
        await guest.until("ended")
    return marks


async def test_five_concurrent_calls_keep_the_event_loop_responsive(tmp_path: Path) -> None:
    config = settings(tmp_path, voice_model_dir=str(REPO / "data" / "models"))
    vad = build_vad(config)
    app = create_app(
        config,
        stt=FakeStt(["do butter naan aur ek lassi"] * SESSIONS * TURNS, delay_s=0.3),
        tts=FakeTts(ms_per_word=60, delay_s=0.1),
        agent=FakeAgent(
            [reply("Do butter naan add kiye.", "Aur kuch chahiye?")] * SESSIONS * TURNS,
            delay_s=0.05,
        ),
        calls=FakeCalls(),
        vad=vad,
    )
    async with serve(app) as base:
        app.state.lag.reset()
        await asyncio.sleep(2.0)  # the idle floor: timer granularity, no calls
        idle = app.state.lag.stats()
        app.state.lag.reset()
        results = await asyncio.gather(*(_guest(base) for _ in range(SESSIONS)))
        stats = app.state.lag.stats()
    report = {
        "vad": getattr(vad, "__name__", "SileroVad"),
        "sessions": SESSIONS,
        "idle": idle,
        "loaded": stats,
    }
    print(f"\nvoice load: {json.dumps(report)}")  # noqa: T201 - recorded in HANDOFF
    assert all(len(marks) == TURNS for marks in results)
    assert all(not m["truncated"] for marks in results for m in marks)
    assert stats["n"]
    assert stats["n"] > 100
    assert stats["p99_ms"] is not None
    assert stats["p99_ms"] < LAG_P99_MS
    assert stats["max_ms"] is not None
    assert stats["max_ms"] < LAG_MAX_MS
