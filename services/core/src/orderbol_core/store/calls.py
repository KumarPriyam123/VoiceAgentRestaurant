"""Calls, their transcripts and latency marks (I7: nothing is stored before the
recording notice has played).

Latency marks are one object per guest turn: milliseconds since the call started,
taken by the voice service (and, for ``first_audio_played``, reported by the
browser). Stage durations are measured from ``speech_end``.
"""

from __future__ import annotations

import datetime as dt
import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Date, cast, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.errors import ConflictError, InvalidError, NotFoundError
from orderbol_core.schema import (
    calls,
    carts,
    deleted_call_costs,
    guest_contacts,
    orders,
    tables,
    transcript_turns,
)
from orderbol_core.store.menu import Restaurant

# mark -> what the stage measures (all from the end of the guest's speech)
STAGES = {
    "stt_final": "stt_ms",
    "llm_first_text": "llm_first_text_ms",
    "tts_first_audio": "tts_first_audio_ms",
    "first_audio_played": "first_audio_played_ms",
}
MARK_NAMES = ("speech_end", *STAGES)

# A call that never reported its end (a crash) counts as over after this long.
STALE_CALL = dt.timedelta(hours=1)


@dataclass(frozen=True)
class CallRow:
    id: UUID
    pipeline: str
    channel: str
    table_number: int | None
    started_at: dt.datetime
    ended_at: dt.datetime | None
    consent_played: bool
    outcome: str | None
    cart_id: UUID | None
    recording_path: str | None
    latency_marks: list[dict[str, Any]]
    turns: int
    cost_estimate_paise: int | None
    script_id: str | None
    line: str
    flagged_for_review: bool = False
    review_note: str | None = None
    flagged_at: dt.datetime | None = None
    usage: dict[str, Any] | None = None
    summary: str | None = None


async def create_call(
    conn: AsyncConnection,
    restaurant: Restaurant,
    *,
    pipeline: str,
    channel: str,
    table_number: int | None,
    script_id: str | None = None,
    line: str = "browser",
) -> UUID:
    table_id = None
    if table_number is not None:
        table_id = (
            await conn.execute(
                select(tables.c.id).where(
                    tables.c.restaurant_id == restaurant.id, tables.c.number == table_number
                )
            )
        ).scalar_one_or_none()
        if table_id is None:
            raise InvalidError("UNKNOWN_TABLE", "no such table", {"table_number": table_number})
    call_id: UUID = (
        await conn.execute(
            calls.insert()
            .values(
                id=uuid.uuid4(),
                restaurant_id=restaurant.id,
                pipeline=pipeline,
                channel=channel,
                table_id=table_id,
                script_id=script_id,
                line=line,
            )
            .returning(calls.c.id)
        )
    ).scalar_one()
    return call_id


async def _lock(conn: AsyncConnection, call_id: UUID) -> Any:
    row = (await conn.execute(select(calls).where(calls.c.id == call_id).with_for_update())).first()
    if row is None:
        raise NotFoundError("CALL_NOT_FOUND", "no such call", {"call_id": str(call_id)})
    return row


def _open(row: Any) -> None:
    if row.ended_at is not None:
        raise ConflictError("CALL_ENDED", "the call has ended", {"call_id": str(row.id)})


def _consented(row: Any) -> None:
    if not row.consent_played:
        raise ConflictError(
            "CONSENT_REQUIRED",
            "nothing is stored before the recording notice has played",
            {"call_id": str(row.id)},
        )


async def mark_consent(conn: AsyncConnection, call_id: UUID) -> None:
    row = await _lock(conn, call_id)
    _open(row)
    await conn.execute(update(calls).where(calls.c.id == call_id).values(consent_played=True))


async def add_turn(
    conn: AsyncConnection,
    call_id: UUID,
    *,
    role: str,
    text: str,
    started_at: dt.datetime | None,
    ended_at: dt.datetime | None,
) -> int:
    row = await _lock(conn, call_id)  # the row lock also orders concurrent turns
    _open(row)
    _consented(row)
    last = (
        await conn.execute(
            select(func.max(transcript_turns.c.seq)).where(transcript_turns.c.call_id == call_id)
        )
    ).scalar_one()
    seq = (last or 0) + 1
    await conn.execute(
        transcript_turns.insert().values(
            call_id=call_id,
            seq=seq,
            role=role,
            text=text,
            started_at=started_at,
            ended_at=ended_at,
        )
    )
    return seq


async def add_marks(conn: AsyncConnection, call_id: UUID, marks: Mapping[str, Any]) -> None:
    row = await _lock(conn, call_id)
    _consented(row)
    await conn.execute(
        update(calls)
        .where(calls.c.id == call_id)
        .values(latency_marks=calls.c.latency_marks.op("||")(cast([dict(marks)], JSONB)))
    )


async def end_call(
    conn: AsyncConnection,
    call_id: UUID,
    *,
    outcome: str,
    cart_id: UUID | None,
    recording_path: str | None,
    cost_estimate_paise: int | None,
    usage: dict[str, Any] | None = None,
) -> None:
    row = await _lock(conn, call_id)
    _open(row)
    if recording_path is not None:
        _consented(row)
    await conn.execute(
        update(calls)
        .where(calls.c.id == call_id)
        .values(
            ended_at=func.now(),
            outcome=outcome,
            cart_id=cart_id,
            recording_path=recording_path,
            cost_estimate_paise=cost_estimate_paise,
            usage=usage,
        )
    )


async def set_summary(
    conn: AsyncConnection,
    call_id: UUID,
    *,
    summary: str,
    usage: dict[str, Any],
    cost_estimate_paise: int | None,
) -> None:
    """Store a finished call's summary, and its usage and cost with the summary counted
    in. The first one stays: the job that writes it can run twice."""
    row = await _lock(conn, call_id)
    if row.ended_at is None:
        raise ConflictError("CALL_NOT_ENDED", "the call is still going on")
    _consented(row)
    if row.summary is not None:
        return
    await conn.execute(
        update(calls)
        .where(calls.c.id == call_id)
        .values(summary=summary, usage=usage, cost_estimate_paise=cost_estimate_paise)
    )


def _query() -> Any:
    turns = (
        select(func.count())
        .where(transcript_turns.c.call_id == calls.c.id)
        .scalar_subquery()
        .label("turns")
    )
    return select(calls, tables.c.number.label("table_number"), turns).outerjoin(
        tables, tables.c.id == calls.c.table_id
    )


def _row(r: Any) -> CallRow:
    return CallRow(
        id=r.id,
        pipeline=r.pipeline,
        channel=r.channel,
        table_number=r.table_number,
        started_at=r.started_at,
        ended_at=r.ended_at,
        consent_played=r.consent_played,
        outcome=r.outcome,
        cart_id=r.cart_id,
        recording_path=r.recording_path,
        latency_marks=list(r.latency_marks),
        turns=r.turns,
        cost_estimate_paise=r.cost_estimate_paise,
        script_id=r.script_id,
        line=r.line,
        flagged_for_review=bool(r.flagged_for_review),
        review_note=r.review_note,
        flagged_at=r.flagged_at,
        usage=r.usage,
        summary=r.summary,
    )


async def get_call(conn: AsyncConnection, call_id: UUID) -> tuple[CallRow, list[dict[str, Any]]]:
    row = (await conn.execute(_query().where(calls.c.id == call_id))).first()
    if row is None:
        raise NotFoundError("CALL_NOT_FOUND", "no such call", {"call_id": str(call_id)})
    turns = (
        await conn.execute(
            select(transcript_turns.c.seq, transcript_turns.c.role, transcript_turns.c.text)
            .where(transcript_turns.c.call_id == call_id)
            .order_by(transcript_turns.c.seq)
        )
    ).all()
    return _row(row), [{"seq": t.seq, "role": t.role, "text": t.text} for t in turns]


async def list_calls(
    conn: AsyncConnection,
    restaurant: Restaurant,
    *,
    limit: int,
    pipeline: str | None = None,
    flagged: bool | None = None,
    line: str | None = None,
) -> list[CallRow]:
    query = _query().where(calls.c.restaurant_id == restaurant.id)
    if pipeline is not None:
        query = query.where(calls.c.pipeline == pipeline)
    if flagged is not None:
        query = query.where(calls.c.flagged_for_review.is_(flagged))
    if line is not None:
        query = query.where(calls.c.line == line)
    rows = (await conn.execute(query.order_by(calls.c.started_at.desc()).limit(limit))).all()
    return [_row(r) for r in rows]


async def set_flag(
    conn: AsyncConnection,
    call_id: UUID,
    *,
    flagged: bool,
    note: str | None,
) -> CallRow:
    await _lock(conn, call_id)
    await conn.execute(
        update(calls)
        .where(calls.c.id == call_id)
        .values(
            flagged_for_review=flagged,
            review_note=note if flagged else None,
            flagged_at=func.now() if flagged else None,
        )
    )
    row = (await conn.execute(_query().where(calls.c.id == call_id))).first()
    if row is None:  # pragma: no cover - row was locked above
        raise NotFoundError("CALL_NOT_FOUND", "no such call", {"call_id": str(call_id)})
    return _row(row)


async def count_calls_today(conn: AsyncConnection, restaurant: Restaurant) -> int:
    """Count calls started on the restaurant's current local business date."""
    count: int = (
        await conn.execute(
            select(func.count())
            .select_from(calls)
            .where(
                calls.c.restaurant_id == restaurant.id,
                cast(func.timezone(restaurant.timezone, calls.c.started_at), Date)
                == cast(func.timezone(restaurant.timezone, func.now()), Date),
            )
        )
    ).scalar_one()
    return count


def stage_durations(marks: Mapping[str, Any]) -> dict[str, float]:
    """One turn's stage durations in ms; stages whose marks are missing are left out."""
    end = marks.get("speech_end")
    if not isinstance(end, int | float):
        return {}
    out: dict[str, float] = {}
    for mark, stage in STAGES.items():
        value = marks.get(mark)
        if isinstance(value, int | float) and value >= end:
            out[stage] = float(value - end)
    return out


def nearest_rank(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile (the same definition as the ASR eval)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(q * len(ordered))) - 1]


def latency_summary(rows: Sequence[CallRow]) -> dict[str, dict[str, float | int | None]]:
    per_stage: dict[str, list[float]] = {stage: [] for stage in STAGES.values()}
    for row in rows:
        for marks in row.latency_marks:
            for stage, ms in stage_durations(marks).items():
                per_stage[stage].append(ms)
    return {
        stage: {"n": len(v), "p50": nearest_rank(v, 0.5), "p95": nearest_rank(v, 0.95)}
        for stage, v in per_stage.items()
    }


def going_on(started_at: dt.datetime, ended_at: dt.datetime | None) -> bool:
    return ended_at is None and started_at > dt.datetime.now(dt.UTC) - STALE_CALL


async def delete_call(
    conn: AsyncConnection, restaurant: Restaurant, call_id: UUID, *, unknown_cost_paise: int
) -> None:
    """Forget a guest at their own request: the call with its transcript and summary, and
    the phone number and notes of the order it led to. The order itself stays, without
    anything that says whose it was. So does what the call cost, in the day's sum
    (``unknown_cost_paise`` if that was never found out)."""
    row = await _lock(conn, call_id)
    if going_on(row.started_at, row.ended_at):
        raise ConflictError("CALL_NOT_ENDED", "the call is still going on")
    if row.cart_id is not None:
        await _forget_guest(conn, carts.c.id == row.cart_id, orders.c.cart_id == row.cart_id)
    spent = insert(deleted_call_costs).from_select(
        ["day", "paise"],
        select(
            cast(func.timezone(restaurant.timezone, calls.c.started_at), Date),
            func.coalesce(calls.c.cost_estimate_paise, unknown_cost_paise),
        ).where(calls.c.id == call_id),
    )
    await conn.execute(
        spent.on_conflict_do_update(
            index_elements=["day"],
            set_={"paise": deleted_call_costs.c.paise + spent.excluded.paise},
        )
    )
    await conn.execute(delete(calls).where(calls.c.id == call_id))


async def _forget_guest(conn: AsyncConnection, in_carts: Any, in_orders: Any) -> None:
    """Take phone numbers and free text out of carts and orders, and drop every contact
    that nothing refers to any more."""
    seen: set[str] = set()
    for table, condition in ((carts, in_carts), (orders, in_orders)):
        found = await conn.execute(
            select(table.c.phone_hash).where(condition, table.c.phone_hash.is_not(None))
        )
        seen.update(found.scalars())
        something = table.c.phone_hash.is_not(None) | table.c.note.is_not(None)
        await conn.execute(
            update(table).where(condition, something).values(phone_hash=None, note=None)
        )
    if seen:
        await _drop_contacts(conn, guest_contacts.c.phone_hash.in_(seen))


async def _drop_contacts(conn: AsyncConnection, condition: Any) -> None:
    await conn.execute(
        delete(guest_contacts).where(
            condition,
            ~exists().where(carts.c.phone_hash == guest_contacts.c.phone_hash),
            ~exists().where(orders.c.phone_hash == guest_contacts.c.phone_hash),
        )
    )


async def delete_expired(
    conn: AsyncConnection, restaurant: Restaurant, *, older_than: dt.datetime
) -> list[tuple[UUID, str | None]]:
    """Delete calls (and, by cascade, their transcripts) that started before ``older_than``,
    and the phone numbers and notes of carts and orders from before it."""
    await _forget_guest(conn, carts.c.updated_at < older_than, orders.c.updated_at < older_than)
    await _drop_contacts(conn, guest_contacts.c.updated_at < older_than)
    rows = (
        await conn.execute(
            delete(calls)
            .where(calls.c.restaurant_id == restaurant.id, calls.c.started_at < older_than)
            .returning(calls.c.id, calls.c.recording_path)
        )
    ).all()
    return [(r.id, r.recording_path) for r in rows]
