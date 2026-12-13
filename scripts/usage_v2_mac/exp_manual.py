"""수동 갱신: POST 202 -> 가짜 공급자 호출 -> snapshot 반영까지 시간, 중복 요청 병합 측정."""
import sys
import time

sys.argv = ["ctl"]  # ctl.main() 을 막기 위해 import 대신 exec
src = open(__file__.replace("exp_manual.py", "ctl.py")).read().rsplit("\nmain()", 1)[0]
exec(src)  # noqa: S102


def fake(**kw):
    call("POST", f"{FAKE}/_ctl", kw)


def flog_count(token):
    return sum(1 for e in call("GET", f"{FAKE}/_log")[1] if e["token"] == token and e.get("status"))


def snap_row(name):
    return next(a for a in call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]["accounts"] if a["name"] == name)


ids = {a["name"]: a["id"] for a in accounts()}
print("== 1) 단일 수동 갱신 지연 (5회)")
for i in range(5):
    pct = 40 + i
    fake(token="tok-a", five_hour=pct)
    time.sleep(2.2 + i * 2.9)  # tick(15s) 위상을 흩는다
    n0 = flog_count("tok-a")
    t0 = time.time()
    st, body, took = call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids["acct-a"]]}, jwt())
    t_fetch = t_reflect = None
    while time.time() - t0 < 60:
        if t_fetch is None:
            log = [e for e in call("GET", f"{FAKE}/_log")[1] if e["token"] == "tok-a" and e["t"] >= t0]
            if log:
                t_fetch = log[0]["t"] - t0
        row = snap_row("acct-a")
        w = {x["key"]: x["percent"] for x in row["windows"]}
        if w.get("five_hour") == pct and not row["refreshing"]:
            t_reflect = time.time() - t0
            break
        time.sleep(0.25)
    print(f"run{i}: POST {st} in {took*1000:.0f}ms | provider call at +{t_fetch:.1f}s | snapshot reflects {pct}% at +{t_reflect:.1f}s | calls={flog_count('tok-a')-n0}")

print("== 2) 중복 요청 병합: 6회 연속 POST(1초 내) + 처리 중 추가 POST")
fake(token="tok-a", five_hour=77)
time.sleep(3)
n0 = flog_count("tok-a")
t0 = time.time()
codes = []
for _ in range(6):
    codes.append(call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids["acct-a"]]}, jwt())[0])
pend = snap_row("acct-a")["refreshing"]
time.sleep(40)
print(f"POST statuses={codes} refreshing_right_after={pend} provider_calls_in_40s={flog_count('tok-a')-n0} (병합이면 1)")
print("== 3) 같은 ID 중복 목록 + 전체(ids=None) 동시")
n = {k: flog_count(k) for k in ("tok-a", "tok-b", "tok-c", "tok-d")}
call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids["acct-a"], ids["acct-a"]]}, jwt())
call("POST", f"{API}/api/accounts/usage/requests", {"ids": None}, jwt())
time.sleep(40)
print({k: flog_count(k) - v for k, v in n.items()}, "(각 1이면 병합)")
