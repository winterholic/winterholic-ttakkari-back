"""Persistent usage invalidation boundary, independent of process generations."""
from __future__ import annotations

import time
import uuid

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.models import AppSetting
from ttakkari.runs import usage

PREFIX = "usage_epoch:"


def key(aid: uuid.UUID) -> str:
    return PREFIX + str(aid)


async def advance(db: AsyncSession, aid: uuid.UUID) -> float:
    """Caller serializes profile changes with the account row lock."""
    at = time.time()
    stmt = insert(AppSetting).values(key=key(aid), value={"at": at})
    await db.execute(stmt.on_conflict_do_update(index_elements=[AppSetting.key],
                                               set_={"value": stmt.excluded.value}))
    return at


async def discard(db: AsyncSession, aid: uuid.UUID) -> None:
    await db.execute(delete(AppSetting).where(AppSetting.key == key(aid)))


async def cutoff(db: AsyncSession, aid: uuid.UUID) -> float:
    row = await db.get(AppSetting, key(aid), populate_existing=True)
    return float(row.value["at"]) if row else 0.0


async def sync(db: AsyncSession) -> None:
    for row in await db.scalars(select(AppSetting).where(AppSetting.key.startswith(PREFIX))):
        try:
            aid, at = uuid.UUID(row.key[len(PREFIX):]), float(row.value["at"])
        except (TypeError, ValueError, KeyError):
            continue
        usage.apply_invalidation(aid, at)
