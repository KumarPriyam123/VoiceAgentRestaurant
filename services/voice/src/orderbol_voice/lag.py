"""Event-loop lag: how late a 50 ms timer fires. Blocking work on the loop (sync
STT, heavy CPU) shows up here before guests hear it as stutter."""

from __future__ import annotations

import asyncio
import math
from collections import deque


class LagMonitor:
    def __init__(self, interval_s: float = 0.05, keep: int = 4000) -> None:
        self.interval_s = interval_s
        self.samples: deque[float] = deque(maxlen=keep)
        self._task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            start = loop.time()
            await asyncio.sleep(self.interval_s)
            self.samples.append(max(0.0, (loop.time() - start - self.interval_s) * 1000))

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def reset(self) -> None:
        self.samples.clear()

    def stats(self) -> dict[str, float | int | None]:
        values = sorted(self.samples)

        def rank(q: float) -> float | None:
            if not values:
                return None
            return round(values[max(1, math.ceil(q * len(values))) - 1], 2)

        return {
            "n": len(values),
            "p50_ms": rank(0.5),
            "p99_ms": rank(0.99),
            "max_ms": round(values[-1], 2) if values else None,
        }
