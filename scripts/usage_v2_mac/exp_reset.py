"""reset 시각 경과 후 재관측. 사용: exp_reset.py <account> <scenario> [reset_in=45]
scenario: stale   공급자가 reset 이후에도 같은 낡은 창(과거 resets_at)을 돌려줌 -> 재관측 1회, 0% 합성 없음
          rolled  공급자가 새 창(0%)으로 갱신해 돌려줌 -> 재관측 1회 후 새 값
          fail    reset 직전에 공급자가 500 -> 재관측 시도는 백오프를 따르고 0% 합성 없음"""
import sys
import time

name, scenario = sys.argv[1], sys.argv[2]
reset_in = int(sys.argv[3]) if len(sys.argv) > 3 else 45
sys.argv = ["ctl"]
exec(open(__file__.replace("exp_reset.py", "ctl.py")).read().rsplit("\nmain()", 1)[0])  # noqa: S102
tok = "tok-" + name[-1]
ids = {a["name"]: a["id"] for a in accounts()}


def row():
    return next(a for a in call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]["accounts"] if a["name"] == name)


def calls():
    return [e["t"] for e in call("GET", f"{FAKE}/_log")[1] if e["token"] == tok and e.get("status")]


reset_at = int(time.time()) + reset_in
call("POST", f"{FAKE}/_ctl", {"token": tok, "mode": "ok", "five_hour": 40, "seven_day": 30, "five_reset_at": reset_at, "seven_reset_in": 86400})
call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids[name]]}, jwt())
while not calls() or calls()[-1] < reset_at - reset_in:  # 이번 시나리오의 첫 관측까지
    time.sleep(0.5)
n_before = len(calls())
print(f"[{scenario}] 관측 완료: reset_at=now+{reset_at-time.time():.0f}s, 이후 공급자 호출 기준점 {n_before}")
if scenario == "fail":
    call("POST", f"{FAKE}/_ctl", {"token": tok, "mode": "500"})
elif scenario == "rolled":
    call("POST", f"{FAKE}/_ctl", {"token": tok, "five_hour": 0, "five_reset_at": reset_at + 5 * 3600})
t_end = reset_at + 150
last_print = None
while time.time() < t_end:
    r = row()
    c = r.get("collection") or {}
    w = next((x for x in r["windows"] if x["key"] == "five_hour"), None)
    cur = (w and (w["percent"], w["state"], w.get("resets_at") and w["resets_at"] - reset_at), c.get("consecutive_failures"), len(calls()) - n_before)
    if cur != last_print:
        print(f"t=reset{time.time()-reset_at:+6.1f}s five_hour(percent,state,resets_at-reset)={cur[0]} failures={cur[1]} 재관측 호출수={cur[2]} error={r['error']!r}")
        last_print = cur
    time.sleep(1)
ts = [t - reset_at for t in calls()[n_before:]]
print("재관측 호출 시각(reset 기준 초):", [round(t, 1) for t in ts])
