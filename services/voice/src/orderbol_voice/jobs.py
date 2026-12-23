"""Work that waits until a call is over.

A job is only the call's id. With a queue (SQS) it survives a restart of this service and
is tried again when it fails; after a few failures SQS sets it aside in the dead-letter
queue, which raises an alarm. Without one it runs in this process, once.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

log = logging.getLogger("orderbol.voice")

Handler = Callable[[str], Awaitable[None]]
WAIT_S = 10  # long polling: an empty queue costs one request per this many seconds
RETRY_S = 5


class LocalJobs:
    def __init__(self, handler: Handler) -> None:
        self._handler = handler
        self._running: set[asyncio.Task[None]] = set()

    async def put(self, call_id: str) -> None:
        task = asyncio.create_task(self._run(call_id))
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def _run(self, call_id: str) -> None:
        try:
            await self._handler(call_id)
        except Exception:
            log.exception("job failed", extra={"call_id": call_id})

    async def aclose(self) -> None:
        await asyncio.gather(*self._running)


class SqsJobs:
    """Puts jobs in the queue and works through it. Any number of tasks may do so."""

    def __init__(self, handler: Handler, sqs: Any, queue_url: str) -> None:
        self._handler = handler
        self._sqs = sqs
        self._url = queue_url
        self._worker = asyncio.create_task(self._work())

    async def put(self, call_id: str) -> None:
        from orderbol_voice.aws import AWS_ERRORS

        body = json.dumps({"call_id": call_id})
        try:
            await asyncio.to_thread(self._sqs.send_message, QueueUrl=self._url, MessageBody=body)
        except AWS_ERRORS:
            log.exception("could not queue the job", extra={"call_id": call_id})

    async def _work(self) -> None:
        from orderbol_voice.aws import AWS_ERRORS

        while True:
            try:
                for message in await asyncio.to_thread(self._receive):
                    if await self._handled(message["Body"]):
                        await asyncio.to_thread(
                            self._sqs.delete_message,
                            QueueUrl=self._url,
                            ReceiptHandle=message["ReceiptHandle"],
                        )
            except AWS_ERRORS:
                log.exception("queue unavailable")
                await asyncio.sleep(RETRY_S)

    def _receive(self) -> list[dict[str, Any]]:
        got = self._sqs.receive_message(
            QueueUrl=self._url, MaxNumberOfMessages=1, WaitTimeSeconds=WAIT_S
        )
        messages: list[dict[str, Any]] = got.get("Messages", [])
        return messages

    async def _handled(self, body: str) -> bool:
        """False leaves the message in the queue: it comes back after its timeout."""
        try:
            await self._handler(str(UUID(json.loads(body)["call_id"])))
        except Exception:
            log.exception("job failed")
            return False
        return True

    async def aclose(self) -> None:
        self._worker.cancel()
        await asyncio.gather(self._worker, return_exceptions=True)
