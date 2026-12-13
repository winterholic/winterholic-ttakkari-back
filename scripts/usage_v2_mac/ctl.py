"""격리 백엔드 조작·관측 도구(표준 라이브러리만). 사용: ctl.py <cmd> [args]

add NAME TOKEN [pool]   가짜 토큰이 든 격리 config_dir 로 Claude 계정 생성
snap                    /api/accounts/usage/snapshot 요약(시각은 현재 기준 상대 초)
req [NAME...]           POST /api/accounts/usage/requests (없으면 전체)
fake JSON               가짜 공급자 설정(token 키로 계정별)
flog                    가짜 공급자가 받은 요청 기록
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

API = os.environ.get("UV2_API", "http://127.0.0.1:18941")
FAKE = os.environ.get("UV2_FAKE", "http://127.0.0.1:18950")
UV2 = Path(os.environ.get("UV2", "/tmp/uv2-mac"))
PASSWORD = "uv2-mac-pass-123456"


def call(method: str, url: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json"})
    if token:
        req.add_header("authorization", f"Bearer {token}")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300], time.time() - t0


def jwt() -> str:
    cache = UV2 / "state" / "jwt"
    if cache.exists() and time.time() - cache.stat().st_mtime < 600:
        return cache.read_text()
    status, body, _ = call("POST", f"{API}/api/auth/login", {"password": PASSWORD})
    assert status == 200, (status, body)
    cache.write_text(body["access_token"])
    return body["access_token"]


def accounts() -> list[dict]:
    return call("GET", f"{API}/api/accounts", token=jwt())[1]


def ids_for(names: list[str]) -> list[str] | None:
    if not names:
        return None
    by = {a["name"]: a["id"] for a in accounts()}
    return [by[n] for n in names]


def snap() -> None:
    status, body, took = call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())
    now = time.time()
    print(f"# snapshot {status} {took*1000:.0f}ms now={now:.0f}")
    rel = lambda v: None if not v else round(v - now, 1)  # noqa: E731
    for a in body["accounts"]:
        c = a.get("collection") or {}
        w = {x["key"]: (x["percent"], rel(x.get("resets_at")), x.get("state")) for x in a["windows"]}
        print(json.dumps({
            "name": a["name"], "enabled": a["enabled"], "obs_age": None if not a["updated_at"] else round(now - a["updated_at"], 1),
            "refreshing": a["refreshing"], "stale": a["stale"], "error": a["error"], "freshness": a.get("freshness"),
            "windows": w,
            "last_attempt_ago": None if not c.get("last_attempt_at") else round(now - c["last_attempt_at"], 1),
            "next_due_in": rel(c.get("next_due_at")), "next_minus_attempt": None if not c.get("next_due_at") or not c.get("last_attempt_at") else round(c["next_due_at"] - c["last_attempt_at"], 1),
            "retry_not_before_in": rel(c.get("retry_not_before") or None), "failures": c.get("consecutive_failures"),
            "outcome": c.get("outcome"), "duration_ms": c.get("duration_ms")}, ensure_ascii=False))


def main() -> None:
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "add":
        name, tok = args[0], args[1]
        d = UV2 / "acct" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": tok, "refreshToken": "r", "expiresAt": int((time.time() + 86400 * 30) * 1000)}}))
        print(call("POST", f"{API}/api/accounts", {"name": name, "engine": "claude", "config_dir": str(d), "pool": args[2] if len(args) > 2 else "personal"}, jwt())[:2])
    elif cmd == "snap":
        snap()
    elif cmd == "req":
        ids = ids_for(args)
        t0 = time.time()
        status, body, took = call("POST", f"{API}/api/accounts/usage/requests", {"ids": ids}, jwt())
        print(f"# POST requests -> {status} in {took*1000:.0f}ms at {t0:.3f}", body)
    elif cmd == "fake":
        print(call("POST", f"{FAKE}/_ctl", json.loads(args[0]))[1])
    elif cmd == "flog":
        now = time.time()
        for e in call("GET", f"{FAKE}/_log")[1]:
            print(f"{e['t']:.3f} (-{now-e['t']:.1f}s) token={e['token']} mode={e['mode']} status={e.get('status')}")


main()
