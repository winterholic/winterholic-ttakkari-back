"""Claude 사용량 API(GET /api/oauth/usage)를 흉내 내는 로컬 가짜 공급자. 실제 네트워크 호출 없음.

제어: POST /_ctl  JSON {"mode": "ok|429|429_ra|401|500|hang", "retry_after": 120,
       "five_hour": 10, "seven_day": 30, "five_reset_in": 3600, "seven_reset_in": 86400}
      계정별 응답은 Authorization 의 토큰(accessToken)으로 구분: POST /_ctl {"token": "tok-a", ...}. 토큰 지정이 없으면 기본값.
요청 기록: GET /_log  -> [{"t": epoch, "token": ..., "mode": ..., "status": ...}]
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()
DEFAULT = {"mode": "ok", "retry_after": 120, "five_hour": 10, "seven_day": 30,
           "five_reset_in": 3600, "seven_reset_in": 86400}  # five_reset_at/seven_reset_at(절대 epoch)을 주면 고정 reset
CONFIG: dict[str, dict] = {"*": dict(DEFAULT)}
LOG: list[dict] = []


def cfg_for(token: str) -> dict:
    return CONFIG.get(token) or CONFIG["*"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _send(self, status: int, body: object, headers: dict | None = None) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/_log":
            with LOCK:
                return self._send(200, LOG)
        token = (self.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        if not token.startswith("tok-"):
            # 실계정 토큰이 섞여 들어오면(기본 계정 등) 값을 남기지 않고 거부한다.
            with LOCK:
                LOG.append({"t": time.time(), "token": "<foreign-redacted>", "mode": "rejected", "status": 403})
            return self._send(403, {"error": {"message": "foreign token rejected"}})
        with LOCK:
            c = dict(cfg_for(token))
            now = time.time()
            entry = {"t": now, "token": token, "mode": c["mode"]}
            LOG.append(entry)
        mode = c["mode"]
        if mode == "hang":
            time.sleep(300)
        if mode == "429":
            entry["status"] = 429
            return self._send(429, {"error": {"message": "rate limited"}})
        if mode == "429_ra":
            entry["status"] = 429
            return self._send(429, {"error": {"message": "rate limited"}}, {"retry-after": str(int(c["retry_after"]))})
        if mode == "401":
            entry["status"] = 401
            return self._send(401, {"error": {"message": "invalid token"}})
        if mode == "500":
            entry["status"] = 500
            return self._send(500, {"error": {"message": "boom"}})
        entry["status"] = 200
        self._send(200, {"limits": [
            {"kind": "session", "percent": c["five_hour"], "resets_at": int(c.get("five_reset_at") or now + c["five_reset_in"])},
            {"kind": "weekly_all", "percent": c["seven_day"], "resets_at": int(c.get("seven_reset_at") or now + c["seven_reset_in"])}]})

    def do_POST(self):
        if self.path != "/_ctl":
            return self._send(404, {})
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
        token = body.pop("token", "*")
        with LOCK:
            CONFIG[token] = {**(CONFIG.get(token) or CONFIG["*"]), **body}
        self._send(200, CONFIG[token])


if __name__ == "__main__":
    port = int(sys.argv[1])
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
