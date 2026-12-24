"""Deleting what guests said (I7), after RETENTION_DAYS or when they ask.

A call is kept in three places: core (call, transcript, summary, phone number), the agent
(its memory of the conversation) and here (recordings). n8n runs the retention every night;
by hand: ``scripts/voice.sh retention``."""

from __future__ import annotations

import asyncio
from pathlib import Path

from orderbol_voice.clients import (
    AgentClient,
    CallsClient,
    HttpAgent,
    HttpCalls,
    ServiceError,
)
from orderbol_voice.settings import Settings
from orderbol_voice.storage import RecordingStore, S3Recordings
from pycommon.settings import secret_value


class CallGoingOnError(RuntimeError):
    pass


async def forget_call(
    calls: CallsClient, agent: AgentClient, store: RecordingStore, call_id: str
) -> bool:
    """Delete everything kept about a call; False if there is no such call. Core comes
    last: if a step fails, the call can still be found and the guest can try again."""
    try:
        call = await calls.detail(call_id)
    except ServiceError as err:
        if err.status == 404:
            return False
        raise
    if call["going_on"]:
        raise CallGoingOnError
    await store.delete(call_id)
    await agent.forget(f"call:{call_id}")
    await calls.delete(call_id)
    return True


async def run_retention(
    calls: CallsClient, agent: AgentClient, store: RecordingStore, days: int
) -> dict[str, int]:
    """Core first: which recordings go is known only from its answer. The agent goes by the
    age of its conversations and the sweep by the age of the folders, so whatever one run
    misses the next one finds."""
    paths = await calls.retention()
    removed = 0
    for relative in paths:
        removed += await store.delete(relative)
    swept = await store.sweep(days)
    return {
        "calls_deleted": len(paths),
        "recordings_deleted": removed,
        "folders_swept": swept,
        "conversations_deleted": await agent.retention(days),
    }


def build_store(settings: Settings) -> RecordingStore:
    root = Path(settings.voice_recordings_dir)
    if settings.recordings_bucket is None:
        return RecordingStore(root)
    from orderbol_voice.aws import client

    return S3Recordings(root, client("s3"), settings.recordings_bucket)


async def main() -> None:
    settings = Settings()
    token = secret_value(settings.internal_token_voice)
    calls, agent = HttpCalls(settings.core_url, token), HttpAgent(settings.agent_url, token)
    try:
        result = await run_retention(calls, agent, build_store(settings), settings.retention_days)
    finally:
        await calls.aclose()
        await agent.aclose()
    print(result)  # noqa: T201 - a command-line report


if __name__ == "__main__":
    asyncio.run(main())
