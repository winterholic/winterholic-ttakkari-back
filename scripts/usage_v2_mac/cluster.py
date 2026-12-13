"""격리 PostgreSQL 한 개를 띄우고 SIGTERM 까지 유지한다. 운영 DB 는 건드리지 않는다.

사용: python cluster.py <상태폴더>   (상태폴더/db_url 에 접속 URL 을 쓴다)
"""
from __future__ import annotations

import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
import pg_sandbox  # noqa: E402


def main() -> None:
    state = Path(sys.argv[1])
    state.mkdir(parents=True, exist_ok=True)
    cluster = pg_sandbox.start_cluster()
    url = cluster.create_database("ttakkari_uv2")
    (state / "db_url").write_text(url)
    (state / "pg_port").write_text(str(cluster.port))
    stop = []
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    while not stop:
        time.sleep(0.5)
    cluster.stop()


if __name__ == "__main__":
    main()
