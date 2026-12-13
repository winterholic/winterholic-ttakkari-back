"""계정별 사용량 주기 수집. 구독 활성화와 독립적으로 사용량을 관측한다.

계정마다 다음 수집 시각을 따로 둔다.
- 평소 usage_poll_seconds, Run 이 그 계정을 쓰는 중이거나 잔여가 usage_low_remaining_percent 미만이면 usage_poll_busy_seconds.
- 알려진 초기화 시각이 지나면 바로 한 번 더 읽는다(한도가 풀렸는지 빨리 알려고).
- 실패(API 를 못 써서 스트림·세션 로그로 대신한 경우 포함)하면 1/5/15/30분 순으로 늦춘다(최대 usage_backoff_max_seconds).
  로그인이 필요한 실패는 곧 낫지 않으니 15분부터 시작한다. 공급자가 Retry-After 를 주면 백오프 대신 그 시간을 따른다.
- 공급자별 한 계정씩, 전체 최대 3개 공급자를 병렬 수집한다. 같은 공급자 요청은 간격을 둔다.
- Codex는 공식 읽기 RPC를 구독 확인과 공유하되 정기 조회 자체는 활성화하지 않는다.
- 꺼진 계정은 읽지 않는다.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ttakkari.config import Settings, get_settings
from ttakkari.db import sessionmaker
from ttakkari.runs import profiles, usage_epoch, usage_health, usage_queue, usage_store
from ttakkari.runs import usage as usage_mod

log = logging.getLogger(__name__)
TICK_SECONDS = 15.0
GAP_SECONDS = (0.5, 2.0)  # 계정 사이 간격
MIN_REFETCH = 30.0  # 초기화 시각 직후 재조회가 연달아 일어나지 않게
PRUNE_EVERY = 3600.0
MAX_PROVIDER_LANES = 3
CODEX_IDLE_SECONDS = 30 * 60.0
CODEX_BUSY_SECONDS = 5 * 60.0
# U03: 연속 실패 n 번째 재시도까지의 대기(초). 마지막 값이 상한이다.
FAILURE_BACKOFF_SECONDS = (60.0, 300.0, 900.0, 1800.0)
AUTH_MIN_BACKOFF_SECONDS = 900.0

Fetch = Callable[[uuid.UUID, str, str | None], Awaitable[usage_mod.Usage]]


@dataclass
class _State:
    next_due: float
    failures: int = 0
    last_fetch: float = 0.0
    retry_not_before: float = 0.0
    last_success: float | None = None
    profile: str | None = None


def lowest_remaining(u: usage_mod.Usage | None, now: float) -> float | None:
    """5시간·주간 창의 가장 낮은 잔여 퍼센트. 초기화 시각이 지난 창은 새로 시작된 것으로 보고 뺀다."""
    left = [w.remaining_percent if w.remaining_percent is not None else 100 - w.percent
            for w in (u.windows if u else [])
            if (w.key in ("five_hour", "seven_day", "copilot_premium_interactions") or w.key.startswith("agy_"))
            and not (w.resets_at and w.resets_at <= now)]
    return min(left) if left else None


def failure_delay(s: Settings, failures: int, *, auth: bool = False) -> float:
    """연속 실패 횟수에 대한 재시도 대기(초). 1/5/15/30분, 로그인 실패는 15분부터."""
    step = FAILURE_BACKOFF_SECONDS[min(max(failures, 1), len(FAILURE_BACKOFF_SECONDS)) - 1]
    if auth:
        step = max(step, AUTH_MIN_BACKOFF_SECONDS)
    return min(step, float(s.usage_backoff_max_seconds))


def jittered(s: Settings, seconds: float, rng: random.Random | None = None) -> float:
    """지터는 줄이는 쪽으로만 흔든다. 늘리면 SLA 상한(30분 등)을 넘는다."""
    return seconds * (1 - (rng or random).uniform(0, max(0.0, min(s.usage_poll_jitter, 0.9))))


def interval_for(s: Settings, *, running: int, remaining: int | None, failures: int, rng: random.Random | None = None,
                 auth: bool = False) -> float:
    """다음 수집까지의 초. 바쁘거나 잔여가 낮으면 busy 주기, 실패가 쌓이면 1/5/15/30분 백오프."""
    busy = running > 0 or (remaining is not None and remaining < s.usage_low_remaining_percent)
    base = failure_delay(s, failures, auth=auth) if failures else float(s.usage_poll_busy_seconds if busy else s.usage_poll_seconds)
    return jittered(s, base, rng)


def reset_passed(u: usage_mod.Usage | None, now: float, last_fetch: float = 0.0) -> bool:
    """측정한 뒤에 초기화 시각이 지난 창이 있나."""
    if u is None or not u.updated_at:
        return False
    return any(w.resets_at and max(u.updated_at, last_fetch) < w.resets_at <= now for w in u.windows)


class Collector:
    def __init__(self, fetch: Fetch | None = None) -> None:
        self._tick_lock = asyncio.Lock()
        self._fetch = fetch or self._default_fetch
        self._state: dict[uuid.UUID, _State] = {}
        self._last_prune = 0.0
        self._subscription_accounts: set[uuid.UUID] = set()

    @staticmethod
    async def _default_fetch(account_id: uuid.UUID, engine: str, config_dir: str | None) -> usage_mod.Usage:
        if engine == "codex":
            from ttakkari.runs.subscription_monitor import observe_codex
            return await observe_codex(account_id, config_dir)
        return await usage_mod.usage_for(account_id, engine, config_dir, refresh=True)

    async def tick(self, now: float | None = None) -> list[uuid.UUID]:
        """수집할 때가 된 켜진 계정을 읽는다. 읽은 계정 id 를 돌려준다."""
        async with self._tick_lock:
            return await self._tick(now)

    async def _tick(self, now: float | None = None) -> list[uuid.UUID]:
        s = get_settings()
        real_clock = now is None
        now = now if now is not None else time.time()
        async with sessionmaker()() as db:
            requests = await usage_queue.pending(db)
            history = await usage_health.load(db)
            # In production the active generation may have changed another
            # process's profile since our last tick.
            if real_clock:
                await usage_epoch.sync(db)
            accounts = await profiles.accounts(db)
            enabled = {a.id for a in accounts if profiles.is_on(a) or profiles.is_on(a, "work")}
            existing = {a.id for a in accounts}
            for orphan in requests.keys() - existing:
                await usage_queue.discard(db, orphan)
            if requests.keys() - existing:
                await db.commit()
            rows = [(a.id, a.engine, a.config_dir) for a in accounts if a.id in enabled or a.id in requests]
        live = {r[0] for r in rows}
        self._subscription_accounts.intersection_update(enabled)
        for gone in set(self._state) - live:
            del self._state[gone]
        counts = await profiles.running_counts_async()
        lanes: dict[str, list[tuple[uuid.UUID, str | None, _State]]] = {}
        for i, (aid, engine, cdir) in enumerate(rows):
            if aid in enabled and engine in ("codex", "antigravity"):
                # Preserve the durable weekly activation reservation; observation
                # below is independent and never dispatches a model turn.
                from ttakkari.runs.subscription_monitor import ensure
                try:
                    await ensure(aid, now=now, recover=aid not in self._subscription_accounts)
                    self._subscription_accounts.add(aid)
                except Exception as exc:  # noqa: BLE001
                    log.warning("subscription reservation check failed: %s", type(exc).__name__)
            st = self._state.get(aid)
            identity = usage_health.fingerprint(engine, cdir)
            if st is not None and st.profile is not None and st.profile != identity:
                st = None
            if st is None:
                # 시작 직후에 몰리지 않게 계정마다 몇 초씩 엇갈려 첫 수집을 한다.
                self._state[aid] = st = _State(next_due=now + 1 + i * 3 + random.uniform(0, 2), profile=identity)
                saved = history.get(aid)
                if saved and saved[0] == identity:
                    h = saved[1]
                    st.next_due = max(now, h.next_due_at or now)
                    st.failures = h.consecutive_failures
                    st.last_fetch = h.last_attempt_at or 0.0
                    st.retry_not_before = h.retry_not_before
                    st.last_success = h.last_success_at
            cached = usage_mod.cached(aid)
            # Antigravity 는 실패 뒤 마지막 관측값을 유지해 초기화 시각이 지난 창이 남는다. 실패가 이어지는 동안엔
            # 그 창이 매번 재조회를 부르지 않게 백오프를 따른다.
            due = now >= st.next_due or (st.failures == 0
                                         and reset_passed(cached, now, st.last_fetch) and now - st.last_fetch >= MIN_REFETCH)
            remaining = lowest_remaining(cached, now)
            busy = counts.get(aid, 0) > 0 or (remaining is not None and remaining < s.usage_low_remaining_percent)
            busy_interval = CODEX_BUSY_SECONDS if engine == "codex" else float(s.usage_poll_busy_seconds)
            # A run that starts after a long idle reservation should not wait
            # the entire idle interval for its next observation.
            if busy and st.failures == 0 and st.last_fetch > 0:
                due = due or now >= st.last_fetch + busy_interval
            # Muse 는 유휴 창을 생략하고, Claude 는 안 쓴 계정의 토큰이 만료돼 실패가 쌓이면 주기가 최대 30분까지 늘어난다.
            # 실행 스트림이 새 관측을 남기면 공급자가 값을 다시 주고 토큰도 갱신됐을 때이므로 백오프를 기다리지 않고 바로 확인한다.
            due = due or (engine in ("muse", "claude") and st.failures > 0 and now - st.last_fetch >= MIN_REFETCH
                          and cached is not None and (cached.updated_at or 0) > st.last_fetch)
            if (due or aid in requests) and now >= st.retry_not_before:
                lanes.setdefault(engine, []).append((aid, cdir, st))

        gate = asyncio.Semaphore(MAX_PROVIDER_LANES)

        async def collect_lane(engine: str, items: list[tuple[uuid.UUID, str | None, _State]]) -> list[tuple[uuid.UUID, bool]]:
            results: list[tuple[uuid.UUID, bool]] = []
            # Prioritize the most overdue account within a provider.
            for aid, cdir, st in sorted(items, key=lambda item: (item[0] not in requests, item[2].next_due)):
                if results:
                    await asyncio.sleep(random.uniform(*GAP_SECONDS))
                async with gate:
                    began = time.monotonic()
                    try:
                        u = await self._fetch(aid, engine, cdir)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("usage fetch crashed: %s", type(exc).__name__)
                        u = usage_mod.Usage(error=type(exc).__name__)
                finished = time.time() if real_clock else now
                ok = u.source in ("api", "antigravity_cli", "muse_cli", "copilot_sdk") and bool(u.windows or u.quota_unlimited) and not u.error
                is_muse_reset_idle = engine == "muse" and u.login == "ok" and bool(u.error and "초기화 시각 경과" in u.error)
                if ok and profiles.auth_failed(aid):
                    profiles.clear_auth_failed(aid)
                if not ok and u.error:
                    log.warning("usage fetch failed (%s, failures=%d): %s", engine, st.failures + 1, usage_health.classify(u, ok))
                if ok:
                    st.failures = 0
                elif is_muse_reset_idle:
                    st.failures = min(st.failures, 1)
                else:
                    st.failures += 1
                st.last_fetch = finished
                remaining = lowest_remaining(usage_mod.cached(aid), finished)
                outcome = usage_health.classify(u, ok)
                if engine == "codex":
                    busy = counts.get(aid, 0) > 0 or (remaining is not None and remaining < s.usage_low_remaining_percent)
                    # A 12-hour activation timer is not a freshness guarantee.
                    # Keep independent read RPCs conservative, including on failure.
                    base = CODEX_BUSY_SECONDS if busy else CODEX_IDLE_SECONDS
                    delay = jittered(s, failure_delay(s, st.failures, auth=outcome == "auth") if st.failures else base)
                else:
                    # A Muse window that reset while unused is normal, not a failure to back off from.
                    delay = interval_for(s, running=counts.get(aid, 0), remaining=remaining,
                                         failures=0 if is_muse_reset_idle else st.failures, auth=outcome == "auth")
                # inf/nan/huge values never reach the schedule; nan falls back to ordinary backoff.
                retry_after = usage_mod.bounded_retry_after(u.retry_after_seconds)
                if retry_after is not None:
                    # The provider named the time; it wins over our own backoff, and
                    # manual queue requests cannot bypass it.
                    delay = max(1.0, retry_after)
                    st.retry_not_before = finished + delay
                else:
                    # Without a Retry-After header, still honor ordinary backoff
                    # for provider throttling. Manual queue requests cannot bypass it.
                    st.retry_not_before = finished + delay if outcome == "rate_limit" else 0.0
                st.next_due = finished + delay
                if ok:
                    st.last_success = u.updated_at or finished
                try:
                    health = usage_health.Health(last_attempt_at=finished, last_success_at=st.last_success,
                        next_due_at=st.next_due, retry_not_before=st.retry_not_before,
                        consecutive_failures=st.failures, duration_ms=round((time.monotonic() - began) * 1000),
                        outcome=outcome)
                    await usage_health.save(aid, engine, cdir, health)
                except Exception as exc:  # noqa: BLE001
                    log.warning("usage health persistence failed: %s", type(exc).__name__)
                if aid in requests and outcome != "rate_limit":
                    try:
                        await usage_queue.finish(aid, requests[aid])
                    except Exception as exc:  # noqa: BLE001
                        log.warning("usage refresh acknowledgement failed: %s", type(exc).__name__)
                results.append((aid, ok or is_muse_reset_idle or not profiles.limited_until(aid, 100)))
            return results

        # A slow Claude authentication cannot stop a Codex or Antigravity read.
        batches = await asyncio.gather(*(collect_lane(engine, items) for engine, items in lanes.items()))
        done = [aid for batch in batches for aid, _ in batch]
        if any(reconsider for batch in batches for _, reconsider in batch):
            from ttakkari.runs.manager import _reconsider_quota_waits
            asyncio.create_task(_reconsider_quota_waits())
        if now - self._last_prune >= PRUNE_EVERY:
            self._last_prune = now
            try:
                async with sessionmaker()() as db:
                    n = await usage_store.prune(db, s.usage_history_days)
                if n:
                    log.info("pruned %d usage samples", n)
            except Exception as e:  # noqa: BLE001
                log.warning("usage prune failed: %s", type(e).__name__)
        return done

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001
                log.warning("usage collector tick failed: %s", type(e).__name__)
            await asyncio.sleep(TICK_SECONDS)
