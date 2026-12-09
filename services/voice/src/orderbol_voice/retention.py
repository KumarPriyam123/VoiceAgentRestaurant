"""Retention (I7): delete calls older than RETENTION_DAYS in core, then their
recordings here, then any recording folder older than that (a call core no longer
knows about). Run on a schedule: ``scripts/retention.sh`` (n8n takes it over in P11)."""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path

from orderbol_voice.clients import CallsClient, HttpCalls
from orderbol_voice.recording import sweep
from orderbol_voice.settings import Settings
from pycommon.settings import secret_value

log = logging.getLogger("orderbol.voice")


def _remove(root: Path, relative: str) -> bool:
    top = Path(relative).parts[0] if relative else ""
    if not top or top in (".", "..") or Path(relative).is_absolute():
        return False
    target = root / top
    if target.is_dir():
        shutil.rmtree(target)
        return True
    return False


async def run_retention(calls: CallsClient, root: Path, days: int) -> dict[str, int]:
    paths = await calls.retention()
    removed = 0
    for relative in paths:
        removed += await asyncio.to_thread(_remove, root, relative)
    swept = await sweep(root, days)
    return {"calls_deleted": len(paths), "recordings_deleted": removed, "folders_swept": len(swept)}


async def main() -> None:
    settings = Settings()
    calls = HttpCalls(settings.core_url, secret_value(settings.internal_token_voice))
    try:
        result = await run_retention(
            calls, Path(settings.voice_recordings_dir), settings.retention_days
        )
    finally:
        await calls.aclose()
    print(result)  # noqa: T201 - a command-line report


if __name__ == "__main__":
    asyncio.run(main())
