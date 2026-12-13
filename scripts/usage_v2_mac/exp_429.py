"""429: Retry-After 준수와 대기 중 수동 요청 보존. 사용: exp_429.py <account> <retry_after|0>"""
import sys
import time

name, ra = sys.argv[1], int(sys.argv[2])
sys.argv = ["ctl"]
exec(open(__file__.replace("exp_429.py", "ctl.py")).read().rsplit("\nmain()", 1)[0])  # noqa: S102
tok = "tok-" + name[-1]
ids = {a["name"]: a["id"] for a in accounts()}


def row():
    return next(a for a in call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]["accounts"] if a["name"] == name)


def calls():
    return [e["t"] for e in call("GET", f"{FAKE}/_log")[1] if e["token"] == tok and e.get("status")]


call("POST", f"{FAKE}/_ctl", {"token": tok, "mode": "429_ra" if ra else "429", "retry_after": ra, "five_hour": 10, "seven_day": 30})
base = len(calls())
t0 = time.time()
call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids[name]]}, jwt())
while len(calls()) == base and time.time() - t0 < 40:
    time.sleep(0.5)
first = calls()[base]
time.sleep(2)
c = row()["collection"]
print(f"1st 429 at +{first-t0:.1f}s: outcome={c['outcome']} failures={c['consecutive_failures']} "
      f"retry_not_before-last={c['retry_not_before']-c['last_attempt_at']:.0f}s next_due-last={c['next_due_at']-c['last_attempt_at']:.0f}s")
# 대기 중 수동 요청 2번: 공급자 호출이 없어야 하고 요청은 보존돼야 한다
call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids[name]]}, jwt())
time.sleep(1)
call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids[name]]}, jwt())
r = row()
print(f"requests during window: refreshing(pending)={r['refreshing']}")
call("POST", f"{FAKE}/_ctl", {"token": tok, "mode": "ok"})  # 이후 공급자는 정상으로 돌아옴
deadline = first + (ra or c["next_due_at"] - c["last_attempt_at"]) + 60
seen = len(calls())
while time.time() < deadline:
    now_calls = calls()
    if len(now_calls) > seen:
        print(f"next provider call at first+{now_calls[seen]-first:.1f}s (Retry-After={ra or 'none'}, total calls in window={len(now_calls)-base})")
        break
    time.sleep(1)
else:
    print("deadline 까지 재호출 없음")
time.sleep(3)
r = row()
print(f"after: refreshing={r['refreshing']} outcome={r['collection']['outcome']} failures={r['collection']['consecutive_failures']}")
