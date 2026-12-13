"""Opt-in daily summary of enabled accounts with no authoritative refresh for 24h."""
from __future__ import annotations

import time
from datetime import UTC, datetime

from ttakkari.db import sessionmaker
from ttakkari.runs import profiles, usage, usage_epoch, usage_health


def overdue(*, observed_at: float | None, created_at: float, now: float) -> bool:
    return now - (observed_at if observed_at is not None else created_at) >= usage_health.CRITICAL_SECONDS


async def scan() -> None:
    from ttakkari.push.preferences import enabled
    from ttakkari.push.service import PushKind, notify

    now = time.time()
    async with sessionmaker()() as db:
        if not await enabled(db, PushKind.usage_health):
            return
        await usage_epoch.sync(db)
        records = await usage_health.load(db)
        delayed = 0
        auth = 0
        for a in await profiles.accounts(db):
            if not (profiles.is_on(a) or profiles.is_on(a, "work")):
                continue
            entry = records.get(a.id)
            health = entry[1] if entry and entry[0] == usage_health.fingerprint(a.engine, a.config_dir) else None
            observed = usage.cached(a.id)
            # A historical session log is not a new provider observation.
            last = observed.updated_at if observed and observed.source in {"api", "stream", "antigravity_cli", "muse_cli", "copilot_sdk"} else None
            if health and health.last_success_at:
                last = max(last or 0, health.last_success_at)
            if overdue(observed_at=last, created_at=a.created_at.timestamp(), now=now):
                delayed += 1
                auth += bool(health and health.outcome == "auth")
    if not delayed:
        return
    day = datetime.fromtimestamp(now, UTC).date().isoformat()
    # One aggregate notification per UTC day; no account names or raw errors.
    await notify(PushKind.usage_health, "AI 사용량 장기 미갱신",
                 f"24시간 이상 미갱신 {delayed}개 · 인증 확인 필요 {auth}개. 계정 관리에서 확인해 주세요.",
                 url="/accounts", dedupe_key=f"usage-health:{day}")
