#!/usr/bin/env bash
# usage: start.sh fake|backend|stop-backend [env overrides in environment]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
source "$ROOT/scripts/usage_v2_mac/env.sh"
export TTAKKARI_DATABASE_URL=$(cat $UV2/state/db_url) PGHOST=127.0.0.1 PGPORT=$(cat $UV2/state/pg_port)
FAKE_PORT=${FAKE_PORT:-18950}; API_PORT=${API_PORT:-18941}
case "$1" in
  fake) cd "$ROOT"; nohup .venv/bin/python scripts/usage_v2_mac/fake_provider.py $FAKE_PORT > $UV2/logs/fake.log 2>&1 & echo $! > $UV2/state/fake.pid ;;
  backend) cd "$ROOT"
    # config_dir 이 없는 기본 계정(~/.claude 등)은 실제 키체인 토큰을 읽는다. 있으면 시작을 거부한다.
    n=$(/opt/homebrew/opt/postgresql@17/bin/psql -h 127.0.0.1 -p "$PGPORT" -d ttakkari_uv2 -Atc "select count(*) from engine_accounts where config_dir is null")
    if [ "$n" != "0" ]; then echo "기본 계정(config_dir 없음) $n 개: 지우고 다시 시작하세요" >&2; exit 2; fi
    nohup .venv/bin/python scripts/usage_v2_mac/run_backend.py $API_PORT http://127.0.0.1:$FAKE_PORT >> $UV2/logs/backend.log 2>&1 & echo $! > $UV2/state/backend.pid ;;
  stop-backend) kill "$(cat $UV2/state/backend.pid)" ;;
esac
