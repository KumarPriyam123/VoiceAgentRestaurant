"""Transactional outbox: events are rows written in the same transaction as the
change they describe, so an event exists if and only if the change committed.
A relay (P06) publishes unpublished rows; nothing here talks to Redis or n8n."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.schema import events_outbox
from pycommon.log import call_id_var
from pycommon.tracing import current_traceparent


@dataclass(frozen=True, slots=True)
class StoredEvent:
    event_id: int
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    payload: dict[str, Any]
    created_at: datetime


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
            traceparent=current_traceparent(),
            call_id=call_id_var.get(),
        )
    )


async def list_events(
    conn: AsyncConnection, *, after_id: int = 0, limit: int = 200
) -> tuple[list[StoredEvent], int]:
    """Return events strictly after ``after_id`` plus the latest outbox id."""
    rows = (
        await conn.execute(
            select(events_outbox)
            .where(events_outbox.c.id > after_id)
            .order_by(events_outbox.c.id.asc())
            .limit(limit)
        )
    ).all()
    latest_id: int = (
        await conn.execute(select(func.coalesce(func.max(events_outbox.c.id), 0)))
    ).scalar_one()
    return (
        [
            StoredEvent(
                event_id=int(r.id),
                aggregate_type=r.aggregate_type,
                aggregate_id=r.aggregate_id,
                event_type=r.event_type,
                payload=dict(r.payload),
                created_at=r.created_at,
            )
            for r in rows
        ],
        int(latest_id),
    )
