"""Per-call recordings (I7): opened only after the recording notice has played
and core has stored the consent. Raw PCM is appended off the event loop and
turned into WAV files when the call ends. Recordings older than RETENTION_DAYS
are deleted by ``sweep``."""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

from orderbol_voice.audio import wav_bytes

FLUSH_BYTES = 64 * 1024
TRACKS = ("guest", "assistant")


class Recording:
    def __init__(self, root: Path, call_id: str) -> None:
        self.dir = root / call_id
        self.relative = call_id
        self._buffers: dict[str, bytearray] = {t: bytearray() for t in TRACKS}
        self._lock = asyncio.Lock()
        self.bytes_written = 0

    @classmethod
    async def open(cls, root: Path, call_id: str) -> Recording:
        rec = cls(root, call_id)
        await asyncio.to_thread(rec.dir.mkdir, parents=True, exist_ok=True)
        return rec

    def _append(self, track: str, data: bytes) -> None:
        with (self.dir / f"{track}.pcm").open("ab") as f:
            f.write(data)

    async def write(self, track: str, pcm: bytes) -> None:
        buf = self._buffers[track]
        buf.extend(pcm)
        if len(buf) >= FLUSH_BYTES:
            await self._flush(track)

    async def _flush(self, track: str) -> None:
        async with self._lock:
            data = bytes(self._buffers[track])
            self._buffers[track].clear()
            if data:
                await asyncio.to_thread(self._append, track, data)
                self.bytes_written += len(data)

    def _finish(self) -> None:
        for track in TRACKS:
            raw = self.dir / f"{track}.pcm"
            if raw.exists():
                (self.dir / f"{track}.wav").write_bytes(wav_bytes(raw.read_bytes()))
                raw.unlink()

    async def close(self) -> None:
        for track in TRACKS:
            await self._flush(track)
        async with self._lock:
            await asyncio.to_thread(self._finish)


def _sweep(root: Path, older_than_s: float) -> list[str]:
    if not root.is_dir():
        return []
    cutoff = time.time() - older_than_s
    removed = []
    for child in root.iterdir():
        if child.is_dir() and child.stat().st_mtime < cutoff:
            shutil.rmtree(child)
            removed.append(child.name)
    return removed


async def sweep(root: Path, retention_days: int) -> list[str]:
    """Delete call folders not modified for ``retention_days``."""
    return await asyncio.to_thread(_sweep, root, retention_days * 86_400)
