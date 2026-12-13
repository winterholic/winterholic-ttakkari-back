"""V2 사용량 실계정 검증용 격리 기동기. 운영 백엔드·DB 와 분리된 포트·DB 로만 뜨고, 모델 추론과 쓰기 호출을 막는다.

- 하위 프로세스(subprocess.Popen 전체, asyncio 포함)와 httpx 요청을 모두 JSONL 로 기록한다(토큰·이메일·경로 원문 없음, 해시 8자리).
- 허용 밖의 호출은 실행하지 않고 BLOCKED 로 기록한다: claude 등 추론 가능 CLI 실행, codex 는 app-server 만, agy 는 --print /usage·/credits 만,
  httpx 는 공급자 사용량 GET 만(reset credit consume 같은 POST 차단).
사용: USAGE_LIVE_LOG=<jsonl> TTAKKARI_DATABASE_URL=... python launch.py <port>
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

LOG = Path(os.environ["USAGE_LIVE_LOG"])
PRODUCTION_PORTS = {8791, 8000}
ALLOWED_GET = {
    ("api.anthropic.com", "/api/oauth/usage"),
    ("chatgpt.com", "/backend-api/wham/usage"),
    ("chatgpt.com", "/backend-api/wham/rate-limit-reset-credits"),
}


def _h(value: str | None) -> str | None:
    return hashlib.sha256(value.encode()).hexdigest()[:8] if value else None


def _log(**row) -> None:
    row["t"] = time.time()
    with LOG.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _argv_allowed(argv: list[str]) -> bool:
    name = os.path.basename(argv[0])
    rest = argv[1:]
    if name == "codex":
        return rest[:1] == ["app-server"]
    if name == "agy":
        return rest[:1] == ["--print"] and rest[1:2] in (["/usage"], ["/credits"])
    if name in {"claude", "copilot", "opencode", "muse", "gemini", "antigravity"}:
        return False  # 이 검증은 해당 공급자 CLI 를 실행하지 않는다(추론 가능성)
    return True


def _check(argv: list[str], env: dict | None) -> dict:
    keys = {k: _h((env or {}).get(k)) for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "HOME") if (env or {}).get(k)}
    base = os.path.basename(argv[0])
    if not _argv_allowed(argv):
        _log(kind="spawn", verdict="BLOCKED", bin=base, argc=len(argv), env=keys)
        raise PermissionError(f"usage-live guard blocked {base}")
    return {"bin": base, "sub": argv[1:2], "env": keys}


# uvicorn[standard] 는 uvloop 를 쓰고, uvloop 의 asyncio 하위 프로세스는 subprocess.Popen 을 거치지 않는다.
# 그래서 asyncio.create_subprocess_exec 와 subprocess.Popen 을 둘 다 감싼다(동기 호출은 Popen).
_orig_popen_init = subprocess.Popen.__init__


def _popen_init(self, args, *a, **kw):  # type: ignore[no-untyped-def]
    info = _check([str(x) for x in (args if isinstance(args, (list, tuple)) else [args])], kw.get("env"))
    _orig_popen_init(self, args, *a, **kw)
    _log(kind="spawn", verdict="ok", pid=self.pid, via="popen", **info)


subprocess.Popen.__init__ = _popen_init  # type: ignore[method-assign]

import asyncio  # noqa: E402

_orig_exec = asyncio.create_subprocess_exec


async def _exec(program, *args, **kw):  # type: ignore[no-untyped-def]
    info = _check([str(program), *map(str, args)], kw.get("env"))
    proc = await _orig_exec(program, *args, **kw)
    _log(kind="spawn", verdict="ok", pid=proc.pid, via="asyncio", **info)
    return proc


asyncio.create_subprocess_exec = _exec  # type: ignore[assignment]
asyncio.subprocess.create_subprocess_exec = _exec  # type: ignore[assignment]

import httpx  # noqa: E402

_orig_send = httpx.AsyncClient.send


async def _send(self, request, **kw):  # type: ignore[no-untyped-def]
    host, path = request.url.host, request.url.path
    auth = request.headers.get("authorization")
    row = {"kind": "http", "method": request.method, "host": host, "path": path, "tok": _h(auth)}
    if request.method != "GET" or (host, path) not in ALLOWED_GET:
        _log(verdict="BLOCKED", **row)
        raise httpx.ConnectError("usage-live guard blocked request")
    began = time.monotonic()
    try:
        r = await _orig_send(self, request, **kw)
    except Exception as exc:  # noqa: BLE001
        _log(verdict="error", err=type(exc).__name__, ms=round((time.monotonic() - began) * 1000), **row)
        raise
    _log(verdict="ok", status=r.status_code, retry_after=r.headers.get("retry-after"),
         ms=round((time.monotonic() - began) * 1000), **row)
    return r


httpx.AsyncClient.send = _send  # type: ignore[method-assign]


def main() -> None:
    port = int(sys.argv[1])
    db = os.environ.get("TTAKKARI_DATABASE_URL", "")
    if port in PRODUCTION_PORTS or urlsplit(db.replace("+asyncpg", "")).path.strip("/") == "ttakkari":
        raise SystemExit("production port/database refused")
    import uvicorn

    uvicorn.run("ttakkari.main:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
