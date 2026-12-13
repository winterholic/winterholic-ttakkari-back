"""Claude 계정 둘이 사용량 캐시를 공유하지 않는다는 것을 합성 계정으로 고정한다.

운영 구버전 캐시에서 계정 두 개(전용 config_dir 와 기본 ~/.claude)가 같은 창 값과 거의 같은 측정 시각을 보인 일이 있었다.
캐시 키(_cache·_stream·_inflight)는 계정 id 이고 조회 입력은 config_dir 별 토큰이다. 같은 로그인이면 공급자가 같은 값을 주는 것이 정상이므로,
키 공유 결함이면 (1) 서로 다른 토큰·값이 섞이고 (2) 측정 시각이 한 번의 조회로 같아진다. 실계정 파일은 읽지 않는다.
"""
import asyncio
import hashlib
import time
from uuid import uuid4

import httpx

from ttakkari.runs import usage


def _api(by_token: dict[str, int], seen: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        token = request.headers["authorization"].removeprefix("Bearer ")
        seen.append(token)
        return httpx.Response(200, json={"limits": [{"kind": "session", "percent": by_token[token], "resets_at": None},
                                                    {"kind": "weekly_all", "percent": by_token[token] + 1, "resets_at": None}]})
    return handler


def _install(monkeypatch, tokens_by_dir: dict[str | None, str], percent_by_token: dict[str, int], seen: list[str]):
    async def oauth(config_dir):
        return {"accessToken": tokens_by_dir[config_dir], "expiresAt": int((time.time() + 3600) * 1000)}

    real = httpx.AsyncClient
    monkeypatch.setattr(usage, "_claude_oauth", oauth)
    monkeypatch.setattr(usage.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(_api(percent_by_token, seen)), **kw))


def _pct(u: usage.Usage) -> list[int]:
    return [w.percent for w in u.windows]


async def test_two_claude_accounts_with_different_config_dirs_keep_separate_values(monkeypatch):
    usage.clear_cache()
    a, b = uuid4(), uuid4()
    seen: list[str] = []
    _install(monkeypatch, {"/acct/a": "tok-a", "/acct/b": "tok-b"}, {"tok-a": 27, "tok-b": 61}, seen)

    ua, ub = await asyncio.gather(usage.usage_for(a, "claude", "/acct/a", refresh=True),
                                  usage.usage_for(b, "claude", "/acct/b", refresh=True))

    assert _pct(ua) == [27, 28] and _pct(ub) == [61, 62]
    assert _pct(usage.cached(a)) == [27, 28] and _pct(usage.cached(b)) == [61, 62]
    assert sorted(seen) == ["tok-a", "tok-b"]  # 계정마다 자기 토큰으로 한 번씩만 조회했다
    assert usage.cached(a).updated_at != usage.cached(b).updated_at  # 별도 조회라 측정 시각도 따로 기록된다


async def test_default_dir_account_does_not_share_cache_with_a_dedicated_dir_account(monkeypatch):
    usage.clear_cache()
    dedicated, default = uuid4(), uuid4()
    seen: list[str] = []
    # 같은 로그인(같은 값)이라도 조회는 둘 다 따로 일어나고 캐시 항목도 둘이다.
    _install(monkeypatch, {"/acct/a": "tok-a", None: "tok-default"}, {"tok-a": 27, "tok-default": 27}, seen)

    await usage.usage_for(dedicated, "claude", "/acct/a", refresh=True)
    await asyncio.sleep(0.02)
    await usage.usage_for(default, "claude", None, refresh=True)

    assert seen == ["tok-a", "tok-default"]
    assert usage._cache[dedicated][0] != usage._cache[default][0]
    assert _pct(usage.cached(dedicated)) == _pct(usage.cached(default)) == [27, 28]  # 같은 값은 공급자 응답이 같아서다


async def test_a_failed_read_of_one_account_does_not_change_the_other(monkeypatch):
    usage.clear_cache()
    a, b = uuid4(), uuid4()
    seen: list[str] = []
    _install(monkeypatch, {"/acct/a": "tok-a", "/acct/b": "tok-b"}, {"tok-a": 27, "tok-b": 61}, seen)
    await usage.usage_for(a, "claude", "/acct/a", refresh=True)
    before = usage.cached(a)

    monkeypatch.setattr(usage, "_claude_oauth", lambda config_dir: _none())
    failed = await usage.usage_for(b, "claude", "/acct/b", refresh=True)

    assert failed.error and not failed.windows
    assert usage.cached(a) == before and _pct(usage.cached(a)) == [27, 28]


async def _none():
    return None


def test_run_stream_observation_is_attributed_to_one_account_only():
    usage.clear_cache()
    a, b = uuid4(), uuid4()
    usage.remember_stream(a, [usage.Window("five_hour", "5시간", 43, None)])

    assert _pct(usage.cached(a)) == [43]
    assert usage.cached(b) is None


def test_keychain_service_name_is_per_config_dir():
    names = {usage.keychain_service(d) for d in ("/acct/a", "/acct/b", None)}
    assert len(names) == 3
    assert usage.keychain_service("/acct/a") == f"{usage.KEYCHAIN}-{hashlib.sha256(b'/acct/a').hexdigest()[:8]}"
    assert usage.keychain_service(None) == usage.KEYCHAIN
