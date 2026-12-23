"""Retention (I7): delete calls older than RETENTION_DAYS in core, then their
recordings here, then any recording folder older than that (a call core no longer
knows about). Run on a schedule: ``scripts/retention.sh`` (n8n takes it over in P11)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from orderbol_voice.clients import CallsClient, HttpCalls
from orderbol_voice.settings import Settings
from orderbol_voice.storage import RecordingStore, S3Recordings
from pycommon.settings import secret_value


async def run_retention(calls: CallsClient, store: RecordingStore, days: int) -> dict[str, int]:
    paths = await calls.retention()
    removed = 0
    for relative in paths:
        removed += await store.delete(relative)
    swept = await store.sweep(days)
    return {"calls_deleted": len(paths), "recordings_deleted": removed, "folders_swept": swept}


def build_store(settings: Settings) -> RecordingStore:
    root = Path(settings.voice_recordings_dir)
    if settings.recordings_bucket is None:
        return RecordingStore(root)
    from orderbol_voice.aws import client

    return S3Recordings(root, client("s3"), settings.recordings_bucket)


async def main() -> None:
    settings = Settings()
    calls = HttpCalls(settings.core_url, secret_value(settings.internal_token_voice))
    try:
        result = await run_retention(calls, build_store(settings), settings.retention_days)
    finally:
        await calls.aclose()
    print(result)  # noqa: T201 - a command-line report


if __name__ == "__main__":
    asyncio.run(main())
