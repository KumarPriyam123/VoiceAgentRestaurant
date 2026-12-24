"""Who may call while the demo is open to the public, and when it is paused (P14).

An invite code lets someone call a few times a day. The gateway exchanges it for a pass:
good for one call, for two minutes. The voice service redeems the pass before it opens
anything that costs money. Both steps look at what today's calls have cost.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Date, cast, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from orderbol_core.errors import ForbiddenError, LimitError, NotFoundError, ServiceUnavailableError
from orderbol_core.schema import calls, deleted_call_costs, demo_invites, demo_passes
from orderbol_core.store.menu import Restaurant

PASS_LIFETIME = dt.timedelta(minutes=2)
# A pass keeps its reserve this long after its use: by then its call is in the log.
HANDOVER = dt.timedelta(seconds=5)
PASS_LOCK = 0x0DE40  # any fixed number: held while a pass is issued
# Without letters and digits that are easy to confuse when read out or typed.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12  # 31^12: about 59 bits, far beyond what the rate limits let anyone try


@dataclass(frozen=True)
class DemoLimits:
    daily_spend_paise: int
    # Counted for each call whose cost is not known (yet), so that calls going on at the
    # same time cannot pass the limit together.
    call_reserve_paise: int


@dataclass(frozen=True)
class Invite:
    id: UUID
    label: str
    calls_per_day: int
    calls_today: int
    expires_at: dt.datetime
    revoked: bool


def new_code() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    return "-".join(raw[i : i + 4] for i in range(0, CODE_LENGTH, 4))


def _hash(secret: str) -> str:
    # Codes and passes are random, so a plain hash cannot be guessed back.
    return hashlib.sha256(secret.encode()).hexdigest()


def _code_hash(code: str) -> str:
    return _hash("".join(ch for ch in code.upper() if ch.isalnum()))


def _today(column: Any, restaurant: Restaurant) -> Any:
    zone = restaurant.timezone
    return cast(func.timezone(zone, column), Date) == cast(func.timezone(zone, func.now()), Date)


async def committed_today(conn: AsyncConnection, restaurant: Restaurant, limits: DemoLimits) -> int:
    """Paise that today's calls have cost, or may still cost."""
    cost = func.coalesce(calls.c.cost_estimate_paise, limits.call_reserve_paise)
    logged = select(func.coalesce(func.sum(cost), 0)).where(
        calls.c.restaurant_id == restaurant.id, _today(calls.c.started_at, restaurant)
    )
    today = cast(func.timezone(restaurant.timezone, func.now()), Date)
    deleted = select(func.coalesce(func.sum(deleted_call_costs.c.paise), 0)).where(
        deleted_call_costs.c.day == today
    )
    unused = demo_passes.c.redeemed_at.is_(None) & (demo_passes.c.expires_at > func.now())
    just_used = demo_passes.c.redeemed_at > func.now() - HANDOVER
    waiting = select(func.count()).where(unused | just_used)
    # In this order: a call that is deleted or starts in between is counted twice, not never.
    counts = [(await conn.execute(query)).scalar_one() for query in (logged, deleted, waiting)]
    return int(counts[0]) + int(counts[1]) + int(counts[2]) * limits.call_reserve_paise


def is_paused(committed: int, limits: DemoLimits) -> bool:
    """There is no room for one more call at the most it may cost."""
    return committed + limits.call_reserve_paise > limits.daily_spend_paise


async def create_invite(
    conn: AsyncConnection, *, label: str, calls_per_day: int, expires_at: dt.datetime
) -> tuple[UUID, str]:
    """A new invite and its code. The code is shown this once; only its hash is stored."""
    code = new_code()
    invite_id = uuid.uuid4()
    await conn.execute(
        insert(demo_invites).values(
            id=invite_id,
            code_hash=_code_hash(code),
            label=label,
            calls_per_day=calls_per_day,
            expires_at=expires_at,
        )
    )
    return invite_id, code


async def list_invites(conn: AsyncConnection, restaurant: Restaurant) -> Sequence[Invite]:
    used = (
        select(func.count())
        .where(
            demo_passes.c.invite_id == demo_invites.c.id,
            demo_passes.c.redeemed_at.is_not(None),
            _today(demo_passes.c.created_at, restaurant),
        )
        .scalar_subquery()
    )
    rows = await conn.execute(
        select(demo_invites, used.label("used")).order_by(demo_invites.c.created_at.desc())
    )
    return [
        Invite(r.id, r.label, r.calls_per_day, r.used, r.expires_at, r.revoked_at is not None)
        for r in rows
    ]


async def revoke_invite(conn: AsyncConnection, invite_id: UUID) -> None:
    done = await conn.execute(
        update(demo_invites)
        .where(demo_invites.c.id == invite_id)
        .values(revoked_at=func.coalesce(demo_invites.c.revoked_at, func.now()))
    )
    if done.rowcount == 0:
        raise NotFoundError("INVITE_NOT_FOUND", "no such invite", {"invite_id": str(invite_id)})


async def issue_pass(
    conn: AsyncConnection, restaurant: Restaurant, limits: DemoLimits, *, code: str
) -> str:
    """Exchange an invite code for a pass. Passes are issued one at a time, so that many
    requests at once cannot get more of them than the code or the day's budget allows."""
    await conn.execute(select(func.pg_advisory_xact_lock(PASS_LOCK)))
    invite = (
        await conn.execute(
            select(demo_invites).where(
                demo_invites.c.code_hash == _code_hash(code),
                demo_invites.c.revoked_at.is_(None),
                demo_invites.c.expires_at > func.now(),
            )
        )
    ).first()
    if invite is None:
        raise ForbiddenError("INVITE_INVALID", "this code is unknown or no longer valid")
    # A pass that expired without a call does not count.
    counted = (
        await conn.execute(
            select(func.count()).where(
                demo_passes.c.invite_id == invite.id,
                _today(demo_passes.c.created_at, restaurant),
                demo_passes.c.redeemed_at.is_not(None) | (demo_passes.c.expires_at > func.now()),
            )
        )
    ).scalar_one()
    if counted >= invite.calls_per_day:
        raise LimitError("INVITE_USED_UP", "this code has no calls left today")
    if is_paused(await committed_today(conn, restaurant, limits), limits):
        raise ServiceUnavailableError("DEMO_PAUSED", "today's budget for calls is used up")
    token = secrets.token_urlsafe(32)
    await conn.execute(
        insert(demo_passes).values(
            token_hash=_hash(token), invite_id=invite.id, expires_at=func.now() + PASS_LIFETIME
        )
    )
    return token


async def redeem_pass(conn: AsyncConnection, *, token: str) -> None:
    """Use a pass for one call. Its cost was reserved when it was issued. Only one of any
    number of requests with the same pass succeeds."""
    done = await conn.execute(
        update(demo_passes)
        .where(
            demo_passes.c.token_hash == _hash(token),
            demo_passes.c.redeemed_at.is_(None),
            demo_passes.c.expires_at > func.now(),
            demo_passes.c.invite_id.in_(
                select(demo_invites.c.id).where(demo_invites.c.revoked_at.is_(None))
            ),
        )
        .values(redeemed_at=func.now())
    )
    if done.rowcount == 0:
        raise ForbiddenError("PASS_INVALID", "this pass was used, has expired or never existed")
