"""계정 사용량 주기 수집·저장·추세(runs/usage_collector.py, usage_store.py)와 account_usage 의 새 필드."""
from __future__ import annotations

import asyncio
import random
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conftest import agent_calls
from sqlalchemy import func, select
from test_account_selection import _three_accounts
from test_orchestrator import _orch, _session

from ttakkari.config import get_settings
from ttakkari.db import sessionmaker
from ttakkari.models import AccountUsageSample, ChatSession, Run, RunStatus, utcnow
from ttakkari.orchestrator.runtime import issue_token
from ttakkari.runs import profiles, usage_store
from ttakkari.runs import usage as usage_mod
from ttakkari.runs import usage_collector as col


@pytest.fixture(autouse=True)
def _poll_defaults(monkeypatch):
    # conftest 는 수집기를 끄려고 주기를 0 으로 둔다. 주기 계산은 기본값으로 시험한다.
    st = get_settings()
    monkeypatch.setattr(st, "usage_poll_seconds", 300)
    monkeypatch.setattr(st, "usage_poll_busy_seconds", 90)


def _w(key: str, percent: int, resets_in: int = 3600) -> usage_mod.Window:
    return usage_mod.Window(key, usage_mod.label_of(key), percent, int(time.time()) + resets_in)


def _u(*windows, source="api") -> usage_mod.Usage:
    return usage_mod.Usage(windows=list(windows), source=source, updated_at=time.time())


async def _samples(account_id) -> list[AccountUsageSample]:
    await usage_store.flush()
    async with sessionmaker()() as db:
        return list(await db.scalars(select(AccountUsageSample).where(AccountUsageSample.account_id == account_id)
                                     .order_by(AccountUsageSample.measured_at)))


# ---- 주기

def test_interval_normal_busy_low_remaining_and_backoff():
    s = get_settings().model_copy(update={"usage_poll_seconds": 300, "usage_poll_busy_seconds": 90, "usage_poll_jitter": 0.0,
                                          "usage_low_remaining_percent": 20, "usage_backoff_max_seconds": 1800})
    assert col.interval_for(s, running=0, remaining=80, failures=0) == 300
    assert col.interval_for(s, running=1, remaining=80, failures=0) == 90
    assert col.interval_for(s, running=0, remaining=19, failures=0) == 90
    assert col.interval_for(s, running=0, remaining=20, failures=0) == 300
    assert col.interval_for(s, running=0, remaining=None, failures=0) == 300
    # U03: 실패 백오프는 기본 주기와 무관하게 1/5/15/30분이다. 바쁜 계정도 같다.
    assert [col.interval_for(s, running=0, remaining=50, failures=n) for n in (1, 2, 3, 4, 9)] == [60, 300, 900, 1800, 1800]
    assert [col.interval_for(s, running=1, remaining=50, failures=n) for n in (1, 2, 3, 4)] == [60, 300, 900, 1800]
    # 로그인이 필요한 실패는 곧 낫지 않으니 15분부터 시작한다.
    assert [col.interval_for(s, running=0, remaining=50, failures=n, auth=True) for n in (1, 2, 3, 4)] == [900, 900, 900, 1800]
    # 운영 상한 설정이 더 짧으면 그 값이 상한이다.
    capped = s.model_copy(update={"usage_backoff_max_seconds": 600})
    assert [col.interval_for(capped, running=0, remaining=50, failures=n) for n in (1, 2, 3, 4)] == [60, 300, 600, 600]


def test_interval_jitter_only_shortens_so_it_never_exceeds_the_sla_ceiling():
    s = get_settings().model_copy(update={"usage_poll_seconds": 300, "usage_poll_jitter": 0.15, "usage_backoff_max_seconds": 1800})
    rng = random.Random(1)
    vals = [col.interval_for(s, running=0, remaining=50, failures=0, rng=rng) for _ in range(200)]
    assert min(vals) >= 300 * 0.85 and max(vals) <= 300 and len(set(vals)) > 50
    for failures in (1, 2, 3, 4, 9):
        nominal = col.failure_delay(s, failures)
        got = [col.interval_for(s, running=0, remaining=50, failures=failures, rng=rng) for _ in range(200)]
        assert max(got) <= nominal <= 1800 and min(got) >= nominal * 0.85


def test_lowest_remaining_ignores_model_windows_and_new_windows():
    now = time.time()
    u = _u(_w("five_hour", 90), _w("seven_day", 40), _w("seven_day_fable", 99))
    assert col.lowest_remaining(u, now) == 10
    u = _u(usage_mod.Window("five_hour", "5시간", 100, int(now) - 5), _w("seven_day", 40))
    assert col.lowest_remaining(u, now) == 60  # 초기화가 지난 5시간 창은 새로 시작됐다
    assert col.lowest_remaining(None, now) is None


# ---- 수집기

async def _accounts(client, auth, make_dir):
    accs = await _three_accounts(client, auth, make_dir)
    return {k: uuid.UUID(v["id"]) for k, v in accs.items()}


async def test_tick_collects_enabled_accounts_only_and_respects_schedule(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    r = await client.patch(f"/api/accounts/{ids['codex']}", json={"enabled": False}, headers=auth)
    assert r.status_code == 200, r.text
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    calls: list[uuid.UUID] = []

    async def fetch(aid, engine, cdir):
        calls.append(aid)
        return _u(_w("five_hour", 30), _w("seven_day", 10))

    c = col.Collector(fetch)
    now = time.time()
    assert await c.tick(now) == []  # 첫 수집은 몇 초 뒤로 엇갈려 잡는다
    done = await c.tick(now + 60)
    assert set(done) == {ids["claude"], ids["claude-2"]} and ids["codex"] not in calls
    assert await c.tick(now + 61) == []  # 방금 읽었다
    assert set(await c.tick(now + 60 + 300 * 1.2)) == {ids["claude"], ids["claude-2"]}


async def test_tick_busy_account_is_polled_faster_and_failure_backs_off(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    for n in ("claude-2", "codex"):
        await client.patch(f"/api/accounts/{ids[n]}", json={"enabled": False}, headers=auth)
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    s = get_settings()
    monkeypatch.setattr(s, "usage_poll_jitter", 0.0)
    ok = {"v": True}

    async def fetch(aid, engine, cdir):
        return _u(_w("five_hour", 30), _w("seven_day", 10)) if ok["v"] else usage_mod.Usage(error="사용량 API 429")

    c = col.Collector(fetch)
    t0 = time.time()
    await c.tick(t0)
    assert await c.tick(t0 + 10) == [ids["claude"]]
    t1 = c._state[ids["claude"]].next_due
    assert 295 <= t1 - (t0 + 10) <= 305  # 놀고 있으면 평소 주기
    rid = uuid.uuid4()
    profiles._in_use[rid] = ids["claude"]
    try:
        await c.tick(t1)
        assert 85 <= c._state[ids["claude"]].next_due - t1 <= 95  # Run 이 쓰는 중이면 busy 주기
    finally:
        profiles.release(rid)
    ok["v"] = False
    t = c._state[ids["claude"]].next_due
    await c.tick(t)
    assert c._state[ids["claude"]].failures == 1
    assert c._state[ids["claude"]].next_due - t == pytest.approx(60, abs=1)  # 첫 실패는 1분 뒤 재시도
    ok["v"] = True
    t = c._state[ids["claude"]].next_due
    await c.tick(t)
    assert c._state[ids["claude"]].failures == 0


async def _single_claude(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    for n in ("claude-2", "codex"):
        await client.patch(f"/api/accounts/{ids[n]}", json={"enabled": False}, headers=auth)
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    monkeypatch.setattr(get_settings(), "usage_poll_jitter", 0.0)
    return ids["claude"]


async def test_consecutive_failures_follow_the_one_five_fifteen_thirty_minute_schedule(client, auth, make_dir, monkeypatch):
    aid = await _single_claude(client, auth, make_dir, monkeypatch)

    async def fetch(a, engine, cdir):
        return usage_mod.Usage(error="사용량 API 500: boom")

    c = col.Collector(fetch)
    t = time.time()
    await c.tick(t)
    t = c._state[aid].next_due
    waits = []
    for _ in range(6):
        await c.tick(t)
        st = c._state[aid]
        waits.append(round(st.next_due - st.last_fetch))
        assert st.retry_not_before == 0  # 429 가 아니면 사용자의 수동 요청이 백오프를 건너뛸 수 있다
        t = st.next_due
    assert waits == [60, 300, 900, 1800, 1800, 1800]


async def test_auth_failure_waits_at_least_fifteen_minutes_not_one(client, auth, make_dir, monkeypatch):
    aid = await _single_claude(client, auth, make_dir, monkeypatch)

    async def fetch(a, engine, cdir):
        return usage_mod.Usage(error="사용량 API 401: invalid token", login="missing")

    c = col.Collector(fetch)
    t = time.time()
    await c.tick(t)
    await c.tick(c._state[aid].next_due)
    st = c._state[aid]
    assert st.failures == 1 and st.next_due - st.last_fetch == pytest.approx(900, abs=1)


async def test_retry_after_replaces_backoff_whether_shorter_or_longer(client, auth, make_dir, monkeypatch):
    aid = await _single_claude(client, auth, make_dir, monkeypatch)
    given = {"v": 20.0}

    async def fetch(a, engine, cdir):
        return usage_mod.Usage(error="사용량 API 429", retry_after_seconds=given["v"])

    c = col.Collector(fetch)
    await c.tick(time.time())
    t = c._state[aid].next_due
    for n in (1, 2, 3):  # 세 번 연속 실패해 백오프가 15분이 돼도 공급자가 20초라 했으면 20초
        await c.tick(t)
        st = c._state[aid]
        assert st.failures == n
        assert st.next_due - st.last_fetch == pytest.approx(20, abs=0.01)
        assert st.retry_not_before == pytest.approx(st.next_due, abs=0.01)
        t = st.next_due
    given["v"] = 2400.0  # 백오프 상한(30분)보다 길게 요구하면 그 시간을 따른다
    await c.tick(t)
    st = c._state[aid]
    assert st.next_due - st.last_fetch == pytest.approx(2400, abs=0.01)
    assert st.retry_not_before == pytest.approx(st.next_due, abs=0.01)


@pytest.mark.parametrize("given", [float("inf"), 1e300, 86400.0 * 365])
async def test_unbounded_retry_after_is_capped_to_a_finite_deadline(client, auth, make_dir, monkeypatch, given):
    aid = await _single_claude(client, auth, make_dir, monkeypatch)

    async def fetch(a, engine, cdir):
        return usage_mod.Usage(error="사용량 API 429", retry_after_seconds=given)

    c = col.Collector(fetch)
    await c.tick(time.time())
    await c.tick(c._state[aid].next_due)
    st = c._state[aid]
    cap = usage_mod.MAX_RETRY_AFTER_SECONDS
    assert st.retry_not_before - st.last_fetch == pytest.approx(cap, abs=0.01)
    assert st.next_due - st.last_fetch == pytest.approx(cap, abs=0.01)
    # 저장·복원하는 건강 정보에도 유한한 시각만 들어간다.
    snap = (await client.get("/api/accounts/usage/snapshot", headers=auth)).json()
    row = next(a for a in snap["accounts"] if a["id"] == str(aid))
    assert row["collection"]["retry_not_before"] == pytest.approx(st.retry_not_before, abs=0.01)


async def test_nan_retry_after_falls_back_to_ordinary_backoff(client, auth, make_dir, monkeypatch):
    aid = await _single_claude(client, auth, make_dir, monkeypatch)

    async def fetch(a, engine, cdir):
        return usage_mod.Usage(error="사용량 API 429", retry_after_seconds=float("nan"))

    c = col.Collector(fetch)
    await c.tick(time.time())
    await c.tick(c._state[aid].next_due)
    st = c._state[aid]
    assert st.next_due - st.last_fetch == pytest.approx(60, abs=0.01)
    assert st.retry_not_before == pytest.approx(st.next_due, abs=0.01)


async def test_rate_limit_without_retry_after_uses_the_first_backoff_step_and_blocks_manual_requests(client, auth, make_dir, monkeypatch):
    aid = await _single_claude(client, auth, make_dir, monkeypatch)
    calls = []

    async def fetch(a, engine, cdir):
        calls.append(a)
        return usage_mod.Usage(error="사용량 API 429")

    c = col.Collector(fetch)
    await c.tick(time.time())
    t = c._state[aid].next_due
    await c.tick(t)
    st = c._state[aid]
    assert st.retry_not_before - st.last_fetch == pytest.approx(60, abs=0.01)
    assert (await client.post("/api/accounts/usage/requests", json={"ids": [str(aid)]}, headers=auth)).status_code == 202
    n = len(calls)
    await c.tick(t + 30)
    assert len(calls) == n, "수동 요청도 429 백오프 안에서는 공급자를 부르지 않는다"
    await c.tick(t + 61)
    assert len(calls) == n + 1


async def test_tick_refetches_right_after_known_reset_time(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    for n in ("claude-2", "codex"):
        await client.patch(f"/api/accounts/{ids[n]}", json={"enabled": False}, headers=auth)
    n_calls = {"n": 0}

    async def fetch(aid, engine, cdir):
        n_calls["n"] += 1
        return _u(_w("five_hour", 100, 3600))

    c = col.Collector(fetch)
    t0 = time.time()
    await c.tick(t0)
    await c.tick(t0 + 10)
    assert n_calls["n"] == 1
    # 측정(캐시) 이후 초기화 시각이 지났다면 다음 주기를 기다리지 않는다.
    usage_mod._cache[ids["claude"]] = (t0, usage_mod.Usage(windows=[usage_mod.Window("five_hour", "5시간", 100, int(t0 + 100))],
                                                           source="api", updated_at=t0 + 50))
    await c.tick(t0 + 150)
    assert n_calls["n"] == 2


async def test_successful_usage_sample_reconsiders_and_dispatches_persisted_quota_wait(
    client, auth, make_dir, monkeypatch,
):
    """Concurrent successful samples feed the real reconsideration transaction and wake a queued Run once."""
    from datetime import timedelta

    from ttakkari.runs import manager as manager_mod
    from ttakkari.runs.events import append

    ids = await _accounts(client, auth, make_dir)
    sess = await _session(client, auth, make_dir)
    until = utcnow() + timedelta(hours=1)
    async with sessionmaker()() as db:
        session_id = uuid.UUID(sess["id"])
        row = await db.get(ChatSession, session_id)
        run = Run(session_id=session_id, workspace_id=row.workspace_id, prompt="resume after usage refresh",
                  engine="antigravity", model="gemini-3.8-flash-high", status=RunStatus.queued,
                  resume_after=until)
        db.add(run)
        await db.flush()
        append(db, run, "run.waiting", {"until": until.isoformat(), "handoff": "keep progress"})
        await db.commit()
        run_id = run.id

    async def available(*_args, **_kwargs):
        return [profiles.Profile(ids["claude"], "claude", "claude", model="sonnet")], []

    dispatches = []

    async def dispatch(session_id):
        dispatches.append(session_id)

    monkeypatch.setattr(manager_mod, "_available_profiles", available)
    monkeypatch.setattr(manager_mod.manager, "dispatch", dispatch)
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))

    async def fetch(*_args):
        return _u(_w("five_hour", 30), _w("seven_day", 20))

    collector = col.Collector(fetch)
    t0 = time.time()
    await collector.tick(t0)
    sampled = await collector.tick(t0 + 60)
    assert sampled
    await asyncio.sleep(0.1)

    async with sessionmaker()() as db:
        updated = await db.get(Run, run_id)
        assert updated.status == RunStatus.queued
        assert updated.resume_after is None
    assert dispatches == [session_id]


# ---- 저장

async def test_record_dedupes_and_load_latest_seeds_cache(client, auth, make_dir):
    ids = await _accounts(client, auth, make_dir)
    aid = ids["claude"]
    u = _u(_w("five_hour", 30), _w("seven_day", 10))
    assert await usage_store.record(aid, u) is True
    assert await usage_store.record(aid, u) is False  # 같은 값
    assert await usage_store.record(aid, _u(_w("five_hour", 31), _w("seven_day", 10))) is False  # 너무 잦다
    usage_store.reset()
    assert await usage_store.record(aid, _u()) is False  # 창이 없으면 남기지 않는다
    rows = await _samples(aid)
    assert len(rows) == 1 and rows[0].source == "api"
    assert [(w["key"], w["percent"]) for w in rows[0].windows] == [("five_hour", 30), ("seven_day", 10)]
    assert "token" not in str(rows[0].windows)

    usage_mod.clear_cache()
    assert usage_mod.cached(aid) is None
    async with sessionmaker()() as db:
        assert await usage_store.load_latest(db) == 1
    got = usage_mod.cached(aid)
    assert got and [(w.key, w.percent) for w in got.windows] == [("five_hour", 30), ("seven_day", 10)]
    assert abs(got.updated_at - rows[0].measured_at.timestamp()) < 1


async def test_sink_saves_stream_and_api_values(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    usage_store.install()
    usage_mod.remember_stream(ids["claude"], [_w("five_hour", 55)])
    rows = await _samples(ids["claude"])
    assert [r.source for r in rows] == ["stream"] and rows[0].windows[0]["percent"] == 55

    async def api(_d):
        return _u(_w("five_hour", 12), _w("seven_day", 3))

    monkeypatch.setattr(usage_mod, "_fetch_claude", api)
    # The secondary Claude account has an explicit config directory. A read
    # from the default root must no longer be accepted by the history fence.
    from ttakkari.models import EngineAccount

    async with sessionmaker()() as db:
        account = await db.get(EngineAccount, ids["claude-2"])
        root = account.config_dir
    assert root is not None
    await usage_mod.usage_for(ids["claude-2"], "claude", None, refresh=True)
    assert not await _samples(ids["claude-2"])
    usage_mod.forget(ids["claude-2"])
    await usage_mod.usage_for(ids["claude-2"], "claude", root, refresh=True)
    rows = await _samples(ids["claude-2"])
    assert [r.source for r in rows] == ["api"]


async def test_run_stream_event_is_saved_while_running(client, auth, make_dir):
    from helpers import run_to_end

    ids = await _accounts(client, auth, make_dir)
    chat = await _session(client, auth, make_dir, engine="claude")
    usage_store.install()
    await run_to_end(client, auth, chat["id"], "hi")
    assert agent_calls()
    rows = await _samples(ids["claude"])
    assert rows and rows[0].source == "stream"
    assert [(w["key"], w["percent"]) for w in rows[0].windows] == [("five_hour", 42), ("seven_day", 10)]


async def test_prune_keeps_recent_and_newest_per_account(client, auth, make_dir):
    ids = await _accounts(client, auth, make_dir)
    old = datetime.now(UTC) - timedelta(days=30)
    async with sessionmaker()() as db:
        for aid, ages in ((ids["claude"], (30, 20, 1)), (ids["claude-2"], (30, 25))):
            for d in ages:
                db.add(AccountUsageSample(account_id=aid, measured_at=datetime.now(UTC) - timedelta(days=d), source="api", plan=None,
                                          windows=[{"key": "five_hour", "percent": 1, "resets_at": None}]))
        await db.commit()
        assert old
        n = await usage_store.prune(db, 14)
    assert n == 3
    async with sessionmaker()() as db:
        assert await db.scalar(select(func.count()).select_from(AccountUsageSample)) == 2
    # 오래됐어도 계정의 마지막 측정값은 남는다.
    assert len(await _samples(ids["claude-2"])) == 1


def test_burn_rate_uses_same_reset_cycle_and_needs_span():
    now = time.time()
    cur = usage_mod.Window("five_hour", "5시간", 40, int(now) + 3600)
    P = usage_store.Point
    pts = [P(now - 7000, 90, int(now) - 3600), P(now - 3600, 10, int(now) + 3600), P(now - 1800, 25, int(now) + 3600),
           P(now, 40, int(now) + 3600)]
    assert usage_store.burn_rate(pts, "five_hour", cur, now) == 30.0  # 지난 주기의 90% 는 뺀다
    assert usage_store.burn_rate(pts[-1:], "five_hour", cur, now) is None
    assert usage_store.burn_rate([P(now - 60, 38, int(now) + 3600), P(now, 40, int(now) + 3600)], "five_hour", cur, now) is None
    assert usage_store.burn_rate([P(now - 3600, 50, int(now) + 3600), P(now, 40, int(now) + 3600)], "five_hour", cur, now) is None


# ---- account_usage 도구

async def test_account_usage_includes_burn_rate_and_min_remaining(client, auth, make_dir):
    ids = await _accounts(client, auth, make_dir)
    orch = await _session(client, auth, make_dir, kind="orchestrator")
    h = _orch(issue_token(orch["id"]))
    now = time.time()
    resets = int(now) + 3 * 3600
    async with sessionmaker()() as db:
        for ago, pct in ((3000, 10), (1800, 25), (0, 40)):
            db.add(AccountUsageSample(account_id=ids["claude"], measured_at=datetime.fromtimestamp(now - ago, UTC), source="api", plan=None,
                                      windows=[{"key": "five_hour", "percent": pct, "resets_at": resets},
                                               {"key": "seven_day", "percent": 20, "resets_at": resets + 86400}]))
        await db.commit()
    usage_mod.remember_stream(ids["claude"], [usage_mod.Window("five_hour", "5시간", 40, resets),
                                              usage_mod.Window("seven_day", "주간", 20, resets + 86400)])
    body = (await client.get("/api/orchestrator/accounts/usage", headers=h)).json()
    c = next(a for a in body["accounts"] if a["name"] == "claude")["usage"]
    f = c["five_hour"]
    assert f["used_percent"] == 40 and c["min_remaining_percent"] == 60
    assert 10799 <= f["resets_in_seconds"] <= 10800
    assert f["burn_percent_per_hour"] == 36.0  # 3000초 동안 +30
    assert f["exhausts_in_seconds"] == 6000 and f["exhausts_before_reset"] is True
    assert c["weekly"]["burn_percent_per_hour"] is None or c["weekly"]["burn_percent_per_hour"] == 0.0
    assert c["stale"] is False
    # 이력이 없는 계정은 속도를 모른다고 알린다.
    usage_mod.remember_stream(ids["claude-2"], [usage_mod.Window("five_hour", "5시간", 5, resets)])
    body = (await client.get("/api/orchestrator/accounts/usage", headers=h)).json()
    c2 = next(a for a in body["accounts"] if a["name"] == "claude-2")["usage"]
    assert c2["five_hour"]["burn_percent_per_hour"] is None and c2["five_hour"]["exhausts_in_seconds"] is None
    assert "5 min" in body["note"]


async def test_stale_threshold_follows_setting(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    orch = await _session(client, auth, make_dir, kind="orchestrator")
    h = _orch(issue_token(orch["id"]))
    usage_mod.remember_stream(ids["claude"], [_w("five_hour", 5)])
    usage_mod._stream[ids["claude"]].updated_at = time.time() - 200
    monkeypatch.setattr(get_settings(), "usage_stale_seconds", 100)
    body = (await client.get("/api/orchestrator/accounts/usage", headers=h)).json()
    assert next(a for a in body["accounts"] if a["name"] == "claude")["usage"]["stale"] is True


# ---- Muse: 유휴 창 생략으로 쌓인 백오프는 새 스트림 관측이 끊는다

async def _muse_collector(client, auth, make_dir, fail):
    ids = await _accounts(client, auth, make_dir)
    for n in ("claude", "claude-2", "codex"):
        await client.patch(f"/api/accounts/{ids[n]}", json={"enabled": False}, headers=auth)
    muse = uuid.UUID((await client.post("/api/accounts", headers=auth, json={"name": "Backoff Muse", "engine": "muse"})).json()["id"])
    calls = []

    async def fetch(aid, engine, cdir):
        calls.append(aid)
        return usage_mod.Usage(login="ok", error="Muse /usage unavailable") if fail["v"] else _u(
            _w("five_hour", 0), _w("seven_day", 30), source="muse_cli")

    return muse, calls, col.Collector(fetch)


def _stream_observation(aid, *, at=None, age=0):
    usage_mod.remember_observation(aid, usage_mod.Usage(
        windows=[_w("five_hour", 0, 17000), _w("seven_day", 30, 86400)], source="muse_cli",
        updated_at=at if at is not None else time.time() - age, login="ok").as_dict())


async def test_muse_backoff_is_cut_short_by_a_new_stream_observation(client, auth, make_dir, monkeypatch):
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    monkeypatch.setattr(get_settings(), "usage_poll_jitter", 0.0)
    fail = {"v": True}
    muse, calls, c = await _muse_collector(client, auth, make_dir, fail)
    t0 = time.time()
    await c.tick(t0 - 10)
    await c.tick(t0 + 5)  # first scheduled poll fails
    n = calls.count(muse)
    st = c._state[muse]
    assert st.failures >= 1 and st.next_due - st.last_fetch >= 59, "backed off for the first 1-minute step"
    assert muse not in await c.tick(st.last_fetch + 10), "nothing new: stay in backoff"
    _stream_observation(muse, at=st.last_fetch + 1)  # a Muse run reported the new window
    assert muse not in await c.tick(st.last_fetch + col.MIN_REFETCH - 1), "no back-to-back refetch"
    fail["v"] = False
    assert muse in await c.tick(st.last_fetch + col.MIN_REFETCH + 1)
    assert calls.count(muse) == n + 1
    assert c._state[muse].failures == 0
    await usage_store.flush()


async def test_muse_backoff_ignores_observations_older_than_the_last_poll(client, auth, make_dir, monkeypatch):
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    monkeypatch.setattr(get_settings(), "usage_poll_jitter", 0.0)
    muse, _calls, c = await _muse_collector(client, auth, make_dir, {"v": True})
    t0 = time.time()
    await c.tick(t0 - 10)
    await c.tick(t0 + 5)
    st = c._state[muse]
    _stream_observation(muse, age=3600)  # replayed history, not news
    assert muse not in await c.tick(st.last_fetch + 40)  # past MIN_REFETCH, still inside the 1-minute backoff
    await usage_store.flush()


async def test_other_engines_keep_plain_backoff_on_new_stream_values(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    for n in ("claude-2", "codex"):
        await client.patch(f"/api/accounts/{ids[n]}", json={"enabled": False}, headers=auth)
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    monkeypatch.setattr(get_settings(), "usage_poll_jitter", 0.0)

    async def fetch(aid, engine, cdir):
        return usage_mod.Usage(error="사용량 API 429")

    c = col.Collector(fetch)
    t0 = time.time()
    await c.tick(t0 - 10)
    await c.tick(t0 + 5)
    st = c._state[ids["claude"]]
    assert st.failures == 1
    usage_mod.remember_stream(ids["claude"], [_w("five_hour", 5)])
    assert ids["claude"] not in await c.tick(st.last_fetch + 40)  # past MIN_REFETCH, still inside the 1-minute backoff
    await usage_store.flush()


async def test_copilot_quota_persists_and_restores_without_inventing_unlimited_percent(client, auth, make_dir):
    ids = await _accounts(client, auth, make_dir)
    aid = ids['claude']
    usage_store.reset()
    sample = usage_mod.Usage(source='copilot_sdk', updated_at=time.time(), windows=[
        usage_mod.Window('copilot_premium_interactions', 'Copilot 월간', 25, int(time.time()) + 86400, 75)],
        quota_unlimited={'copilot_chat': 'Copilot 채팅'})
    assert await usage_store.record(aid, sample)
    usage_mod.forget(aid)
    async with sessionmaker()() as db:
        assert await usage_store.load_latest(db) >= 1
    restored = usage_mod.cached(aid)
    assert restored.source == 'copilot_sdk'
    assert restored.windows == sample.windows
    assert restored.quota_unlimited == sample.quota_unlimited
    assert restored.error is None


def test_burn_rate_does_not_cross_unannounced_usage_decrease():
    now = 100000.0
    reset = 200000
    current = usage_mod.Window("five_hour", "5시간", 70, reset)
    points = [usage_store.Point(now - 1800, 50, reset),
              usage_store.Point(now - 1200, 80, reset),
              usage_store.Point(now - 600, 5, reset),
              usage_store.Point(now, 70, reset)]
    assert usage_store.burn_rate(points, "five_hour", current, now) == 390.0
    assert usage_store.burn_rate(points[:-1], "five_hour", current, now) is None


def test_burn_rate_uses_latest_decrease_when_reset_time_is_missing():
    now = 100000.0
    current = usage_mod.Window("five_hour", "5시간", 9, None)
    points = [usage_store.Point(now - 1800, 40, None),
              usage_store.Point(now - 1200, 2, None),
              usage_store.Point(now - 600, 30, None),
              usage_store.Point(now - 300, 4, None),
              usage_store.Point(now, 9, None)]
    assert usage_store.burn_rate(points, "five_hour", current, now) == 60.0


async def test_slow_claude_does_not_block_codex_observation(client, auth, make_dir, monkeypatch):
    ids = await _accounts(client, auth, make_dir)
    await client.patch(f"/api/accounts/{ids['claude-2']}", json={"enabled": False}, headers=auth)
    monkeypatch.setattr(col, "GAP_SECONDS", (0, 0))
    claude_entered, codex_done, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def fetch(aid, engine, cdir):
        if engine == "claude":
            claude_entered.set()
            await release.wait()
        elif engine == "codex":
            codex_done.set()
        return _u(_w("five_hour", 20))

    collector = col.Collector(fetch)
    now = time.time()
    await collector.tick(now)
    task = asyncio.create_task(collector.tick(now + 60))
    try:
        await asyncio.wait_for(claude_entered.wait(), 2)
        await asyncio.wait_for(codex_done.wait(), 2)
        assert not task.done()
    finally:
        release.set()
        await task


def test_old_reset_does_not_force_repeated_reads_and_agy_low_quota_is_busy():
    now = time.time()
    observed = usage_mod.Usage(windows=[usage_mod.Window("five_hour", "5h", 100, int(now - 10))],
                               updated_at=now - 30, source="api")
    assert col.reset_passed(observed, now, now - 20)
    assert not col.reset_passed(observed, now, now - 1)
    agy = usage_mod.Usage(windows=[usage_mod.Window("agy_gemini_models_weekly", "Gemini", 95, int(now + 100), 5)])
    assert col.lowest_remaining(agy, now) == 5


async def test_quota_drop_is_persisted_without_waiting_for_history_dedup(client, auth, make_dir):
    aid = (await _accounts(client, auth, make_dir))["claude"]
    assert await usage_store.record(aid, _u(_w("seven_day", 90)))
    assert await usage_store.record(aid, _u(_w("seven_day", 2)))
    assert [row.windows[0]["percent"] for row in await _samples(aid)] == [90, 2]


async def test_pending_history_write_from_invalidated_account_is_discarded(client, auth, make_dir):
    aid = (await _accounts(client, auth, make_dir))["claude"]
    token = usage_mod.account_generation(aid)
    usage_mod.forget(aid, invalidate=True)
    assert not await usage_store.record(aid, _u(_w("seven_day", 90)), generation_token=token)
    assert not await _samples(aid)


async def test_persistent_profile_boundary_blocks_old_history_after_restart(client, auth, make_dir):
    from ttakkari.runs import usage_epoch
    aid = (await _accounts(client, auth, make_dir))["claude"]
    before = _u(_w("seven_day", 95))
    assert await usage_store.record(aid, before)
    async with sessionmaker()() as db:
        await usage_epoch.advance(db, aid)
        await db.commit()
    usage_mod.clear_cache()
    async with sessionmaker()() as db:
        await usage_store.load_latest(db, refresh=True)
    assert usage_mod.cached(aid) is None
    late = _u(_w("seven_day", 98))
    late.read_started_at = before.updated_at
    assert not await usage_store.record(aid, late)
    fresh = _u(_w("seven_day", 5))
    fresh.read_started_at = fresh.updated_at
    assert await usage_store.record(aid, fresh)
    usage_mod.clear_cache()
    async with sessionmaker()() as db:
        await usage_store.load_latest(db, refresh=True)
    assert usage_mod.cached(aid).windows[0].percent == 5
