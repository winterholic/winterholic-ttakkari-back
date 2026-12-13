# usage-v2 Mac 실환경 검증 하네스

운영 홈·DB·launchd·실계정과 분리된 격리 환경에서 V2 수집기를 실제 프로세스로 돌린다.
공급자는 `fake_provider.py`(로컬 HTTP)이고 백엔드는 `run_backend.py` 가 `USAGE_URL` 만 가짜 서버로 돌린다.

1. `python scripts/usage_v2_mac/cluster.py /tmp/uv2-mac/state &` 격리 PG(tests/pg_sandbox 재사용)
2. `source scripts/usage_v2_mac/env.sh` 후 DB URL 을 `TTAKKARI_DATABASE_URL` 로 두고 `ttakkari migrate`, `TTAKKARI_NEW_PASSWORD=uv2-mac-pass-123456 ttakkari set-password`
3. 첫 기동 전에 시드된 기본 계정(config_dir 없음)을 지운다. 기본 계정은 실제 키체인 토큰을 읽는다. `start.sh backend` 는 남아 있으면 거부한다.
4. `start.sh fake` / `start.sh backend`(운영 포트 8787·8791·8792 거부, 기본 18941)
5. `ctl.sh add|snap|req|fake|flog`, `exp_*.py` 가 백로그 문서의 측정을 재현한다.
