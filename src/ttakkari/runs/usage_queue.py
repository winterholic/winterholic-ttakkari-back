"""Durable, coalescing manual usage observations, consumed by the existing collector.

One AppSetting per account, no provider calls in the HTTP request. Only the
active generation's existing usage maintenance lease consumes these entries.
"""
from __future__ import annotations

import time
import uuid

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.db import sessionmaker
from ttakkari.models import AppSetting

PREFIX = "usage_refresh:"


def key(account_id: uuid.UUID) -> str:
    return f"{PREFIX}{account_id}"


async def enqueue(db: AsyncSession, account_ids: list[uuid.UUID]) -> None:
    # Ordered inserts prevent competing bulk requests from deadlocking. A pending
    # row is the coalescing fence; repeated requests do not replace its token.
    for aid in sorted(set(account_ids)):
        await db.execute(insert(AppSetting).values(
            key=key(aid), value={"id": str(uuid.uuid4()), "requested_at": time.time()},
        ).on_conflict_do_nothing(index_elements=[AppSetting.key]))


async def pending(db: AsyncSession) -> dict[uuid.UUID, str]:
    rows = await db.scalars(select(AppSetting).where(AppSetting.key.startswith(PREFIX)))
    out = {}
    for row in rows:
        try:
            aid = uuid.UUID(row.key[len(PREFIX):])
            token = row.value["id"]
            if isinstance(token, str):
                out[aid] = token
        except (ValueError, KeyError, TypeError):
            continue
    return out


async def finish(account_id: uuid.UUID, token: str) -> None:
    # A stale worker cannot acknowledge a newer request. Cancellation before
    # completion leaves the row for the next collector/generation.
    async with sessionmaker()() as db:
        await db.execute(delete(AppSetting).where(
            AppSetting.key == key(account_id), AppSetting.value["id"].as_string() == token))
        await db.commit()


async def discard(db: AsyncSession, account_id: uuid.UUID) -> None:
    await db.execute(delete(AppSetting).where(AppSetting.key == key(account_id)))
