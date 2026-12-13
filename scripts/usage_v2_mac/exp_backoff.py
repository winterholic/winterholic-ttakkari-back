"""실패 연속 시 next_due-last_attempt 기록. 수동 요청으로 백오프를 건너뛰며 연속 실패를 빠르게 만든다.
사용: exp_backoff.py <account> <mode: 500|401|429|429_ra> [retry_after] [rounds]"""
import sys
import time

name, mode = sys.argv[1], sys.argv[2]
ra = int(sys.argv[3]) if len(sys.argv) > 3 else 120
rounds = int(sys.argv[4]) if len(sys.argv) > 4 else 6
sys.argv = ["ctl"]
exec(open(__file__.replace("exp_backoff.py", "ctl.py")).read().rsplit("\nmain()", 1)[0])  # noqa: S102

tok = "tok-" + name[-1]
ids = {a["name"]: a["id"] for a in accounts()}


def row():
    return next(a for a in call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]["accounts"] if a["name"] == name)


call("POST", f"{FAKE}/_ctl", {"token": tok, "mode": mode, "retry_after": ra, "five_hour": 10, "seven_day": 30})
prev = (row().get("collection") or {}).get("last_attempt_at") or 0
for i in range(rounds):
    t0 = time.time()
    call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids[name]]}, jwt())
    while time.time() - t0 < 45:
        r = row()
        c = r.get("collection") or {}
        if (c.get("last_attempt_at") or 0) > prev:
            break
        time.sleep(0.5)
    else:
        print(f"round{i}: 45초 안에 새 시도가 없음 (retry_not_before={c.get('retry_not_before')})")
        break
    prev = c["last_attempt_at"]
    print(f"round{i}: failures={c['consecutive_failures']} outcome={c['outcome']} next-last={c['next_due_at']-prev:.0f}s "
          f"retry_not_before-last={(c['retry_not_before'] or prev)-prev:.0f}s error={r['error']!r}")
