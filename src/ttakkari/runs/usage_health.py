"""Durable collector diagnostics and retry deadlines. No credentials or raw errors."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.db import sessionmaker
from ttakkari.models import AppSetting, EngineAccount
from ttakkari.runs.usage import Usage

PREFIX = "usage_health:"
WARN_SECONDS = 2 * 3600
CRITICAL_SECONDS = 24 * 3600


def key(aid: uuid.UUID) -> str:
    return PREFIX + str(aid)


def fingerprint(engine: str, config_dir: str | None) -> str:
    return hashlib.sha256(json.dumps([engine, config_dir]).encode()).hexdigest()


class Health(BaseModel):
    last_attempt_at: float | None = None
    last_success_at: float | None = None
    next_due_at: float | None = None
    retry_not_before: float = 0
    consecutive_failures: int = 0
    duration_ms: int | None = None
    outcome: Literal["ok", "auth", "rate_limit", "timeout", "unobserved", "error"] | None = None


def classify(u: Usage, ok: bool) -> str:
    if ok:
        return "ok"
    error = (u.error or "").lower()
    if u.retry_after_seconds is not None or "429" in error or "rate_limit" in error or "rate limit" in error:
        return "rate_limit"
    if u.login == "missing" or "401" in error or "auth_error" in error or "로그인" in error:
        return "auth"
    if "timeout" in error or "초 안에 끝나지" in error:
        return "timeout"
    return "error" if error else "unobserved"


async def load(db: AsyncSession) -> dict[uuid.UUID, tuple[str, Health]]:
    result = {}
    for row in await db.scalars(select(AppSetting).where(AppSetting.key.startswith(PREFIX))):
        try:
            aid = uuid.UUID(row.key[len(PREFIX):])
            result[aid] = (row.value["profile"], Health.model_validate(row.value))
        except (ValueError, TypeError, KeyError, ValidationError):
            continue
    return result


async def save(aid: uuid.UUID, engine: str, config_dir: str | None, health: Health) -> bool:
    async with sessionmaker()() as db:
        # Avoid resurrecting diagnostics for an account deleted or reassigned
        # while the provider read was pending.
        account = await db.get(EngineAccount, aid, with_for_update=True)
        if not account or (account.engine, account.config_dir) != (engine, config_dir):
            return False
        value = {**health.model_dump(), "profile": fingerprint(engine, config_dir)}
        stmt = insert(AppSetting).values(key=key(aid), value=value)
        await db.execute(stmt.on_conflict_do_update(index_elements=[AppSetting.key],
                                                   set_={"value": stmt.excluded.value}))
        await db.commit()
        return True


async def discard(db: AsyncSession, aid: uuid.UUID) -> None:
    await db.execute(delete(AppSetting).where(AppSetting.key == key(aid)))


def freshness(observed_at: float | None, now: float, enabled: bool) -> str:
    if not enabled:
        return "off"
    if observed_at is None:
        return "unknown"
    age = max(0, now - observed_at)
    return "critical" if age >= CRITICAL_SECONDS else "delayed" if age >= WARN_SECONDS else "recent"
