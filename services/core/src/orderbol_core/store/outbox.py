"""Transactional outbox: events are rows written in the same transaction as the
change they describe, so an event exists if and only if the change committed.
A relay (P06) publishes unpublished rows; nothing here talks to Redis or n8n."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.schema import events_outbox


def _jsonable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


async def emit(
    conn: AsyncConnection,
    *,
    aggregate_type: str,
    aggregate_id: UUID,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    await conn.execute(
        insert(events_outbox).values(
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=_jsonable(payload),
        )
    )
