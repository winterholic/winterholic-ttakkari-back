"""Synthetic usage-account fixture for the isolated Mac performance run.

Writes only to the database it is given. It never contacts a provider and never creates a credential file:
config_dir values point below a throwaway directory that the caller owns. Deterministic for a fixed seed and
reference time, so two runs produce comparable data.

    uv run python scripts/perf/usage_v2_seed.py --database-url postgresql+asyncpg://127.0.0.1:PORT/NAME --config-root /tmp/x
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ttakkari.models import AccountUsageSample, AppSetting, Credential, EngineAccount
from ttakkari.runs import usage_health

PASSWORD = "perf-password-not-a-secret"
STEP_SECONDS = 15 * 60
FIVE_HOUR = 5 * 3600
WEEK = 7 * 86400

# (engine, pool, enabled, state). state: ok | high | limited | stale | delayed | auth | rate_limit | timeout
ROSTER: list[tuple[str, str, bool, str]] = [
    ("claude", "work", True, "ok"), ("claude", "work", True, "high"), ("claude", "personal", False, "ok"),
    ("claude", "personal", True, "stale"), ("claude", "personal", True, "auth"), ("claude", "personal", True, "ok"),
    ("claude", "personal", True, "high"),
    ("codex", "work", True, "ok"), ("codex", "personal", True, "ok"), ("codex", "personal", False, "ok"),
    ("codex", "personal", True, "rate_limit"), ("codex", "personal", True, "delayed"), ("codex", "personal", True, "ok"),
    ("codex", "personal", True, "limited"),
    ("antigravity", "work", True, "ok"), ("antigravity", "personal", True, "timeout"), ("antigravity", "personal", True, "ok"),
    ("antigravity", "personal", True, "ok"), ("antigravity", "personal", True, "ok"), ("antigravity", "personal", True, "high"),
]
LAST_AGE = {"stale": 26 * 3600, "delayed": 3 * 3600}


def windows_at(engine: str, measured: float, level: float) -> list[dict]:
    """Saw-tooth usage: the five-hour window restarts every 5h and the weekly one every 7d."""
    five_reset = (int(measured) // FIVE_HOUR + 1) * FIVE_HOUR
    week_reset = (int(measured) // WEEK + 1) * WEEK
    five = min(100, int(level * ((measured % FIVE_HOUR) / FIVE_HOUR) * 1.6))
    week = min(100, int(level * ((measured % WEEK) / WEEK)))
    if engine == "antigravity":
        return [{"key": "agy_gemini_models_weekly", "label": "Gemini Models · 주간", "percent": week,
                 "resets_at": week_reset, "remaining_percent": float(100 - week)},
                {"key": "agy_claude_models_weekly", "label": "Claude Models · 주간", "percent": max(0, week - 7),
                 "resets_at": week_reset, "remaining_percent": float(100 - max(0, week - 7))}]
    return [{"key": "five_hour", "label": "5시간", "percent": five, "resets_at": five_reset, "remaining_percent": None},
            {"key": "seven_day", "label": "주간", "percent": week, "resets_at": week_reset, "remaining_percent": None}]


def build(config_root: Path, now: float, days: int, seed: int, due: tuple[int, int] = (300, 1700)):
    rng = random.Random(seed)
    accounts, samples, health = [], [], []
    states: dict[str, str] = {}
    for i, (engine, pool, enabled, state) in enumerate(ROSTER):
        aid = uuid.UUID(int=rng.getrandbits(128), version=4)
        name = f"synthetic-{engine}-{i + 1:02d}"
        cdir = str(config_root / name)
        if engine == "antigravity":
            # Antigravity fails closed unless it has a ready managed profile, so give it a real (empty) one.
            from ttakkari import antigravity_accounts as managed
            profile = managed.allocate(config_root, aid)
            profile.manifest.write_text(json.dumps({"version": 1, "account_id": str(aid), "auth_state": "ready",
                                                    "last_error": None}))
            profile.manifest.chmod(0o600)
            cdir = str(profile.home)
        states[cdir] = state
        accounts.append(EngineAccount(id=aid, name=name, engine=engine, config_dir=cdir, enabled=enabled, priority=i,
                                      pool=pool, work_enabled=pool == "work", work_priority=i))
        level = {"high": 95, "limited": 100}.get(state, rng.randint(10, 70))
        last = now - LAST_AGE.get(state, rng.randint(30, 600))
        t = last - days * 86400
        while t <= last:
            ws = windows_at(engine, t, level)
            samples.append(AccountUsageSample(
                account_id=aid, measured_at=datetime.fromtimestamp(t, UTC),
                source="antigravity_cli" if engine == "antigravity" else "api",
                plan={"claude": "max", "codex": "plus", "antigravity": "pro"}[engine], windows=ws,
                credits_balance=rng.randint(100, 900) if engine == "antigravity" else None))
            t += STEP_SECONDS + rng.randint(-60, 60)
        outcome = {"auth": "auth", "rate_limit": "rate_limit", "timeout": "timeout"}.get(state, "ok")
        failed = outcome != "ok"
        health.append(AppSetting(key=usage_health.key(aid), value={
            **usage_health.Health(
                last_attempt_at=now - rng.randint(60, 900), last_success_at=None if failed else last,
                next_due_at=now + rng.randint(*due), consecutive_failures=2 if failed else 0,
                duration_ms=rng.randint(180, 2400), outcome=outcome).model_dump(),
            "profile": usage_health.fingerprint(engine, cdir)}))
    (config_root / "roster.json").write_text(json.dumps(states))  # config_dir -> state, read by the fake providers
    return accounts, samples, health


async def seed(database_url: str, config_root: Path, *, now: float | None = None, days: int = 14, seed_value: int = 20260213,
               due: tuple[int, int] = (300, 1700)) -> dict:
    if make_url(database_url).database == "ttakkari":
        raise SystemExit("refusing to seed the production database name")
    from ttakkari.security.passwords import hash_password
    now = time.time() if now is None else now
    config_root = config_root.resolve()  # the managed-profile safety check rejects any symlinked parent such as /var
    engine = create_async_engine(database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    accounts, samples, health = build(config_root, now, days, seed_value, due)
    async with maker() as db:
        await db.execute(text("TRUNCATE engine_accounts, app_settings, credentials RESTART IDENTITY CASCADE"))
        db.add(Credential(id=1, password_hash=hash_password(PASSWORD)))
        db.add_all(accounts)
        await db.flush()
        for start in range(0, len(samples), 2000):
            db.add_all(samples[start:start + 2000])
            await db.flush()
        db.add_all(health)
        await db.commit()
    await engine.dispose()
    return {"accounts": len(accounts), "samples": len(samples), "health_rows": len(health),
            "enabled": sum(a.enabled for a in accounts), "work": sum(a.pool == "work" for a in accounts)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database-url", required=True)
    p.add_argument("--config-root", required=True, type=Path)
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--seed", type=int, default=20260213)
    a = p.parse_args()
    print(asyncio.run(seed(a.database_url, a.config_root, days=a.days, seed_value=a.seed)))


if __name__ == "__main__":
    main()
