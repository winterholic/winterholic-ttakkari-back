"""격리 V2 백엔드 런처. 공급자 URL 만 가짜 서버로 돌리고 나머지는 제품 코드를 그대로 쓴다.

사용: python run_backend.py <port> <fake_provider_url>
"""
from __future__ import annotations

import sys

import uvicorn

from ttakkari.runs import usage as usage_mod

port, fake = int(sys.argv[1]), sys.argv[2]
assert port not in (8787, 8791, 8792), "운영 포트 금지"
usage_mod.USAGE_URL = fake.rstrip("/") + "/api/oauth/usage"
uvicorn.run("ttakkari.main:app", host="127.0.0.1", port=port, log_level="info")
