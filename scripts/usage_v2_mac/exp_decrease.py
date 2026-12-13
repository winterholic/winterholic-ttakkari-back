"""같은 resets_at 에서 사용량이 줄어드는 비정기 감소: 기록과 추세 반영. 사용: exp_decrease.py <account>"""
import json
import subprocess
import sys
import time

name = sys.argv[1]
sys.argv = ["ctl"]
exec(open(__file__.replace("exp_decrease.py", "ctl.py")).read().rsplit("\nmain()", 1)[0])  # noqa: S102
sys.path.insert(0, __file__.replace("scripts/usage_v2_mac/exp_decrease.py", "src"))
from ttakkari.runs import usage as usage_mod, usage_store  # noqa: E402

tok = "tok-" + name[-1]
ids = {a["name"]: a["id"] for a in accounts()}
PSQL = "/opt/homebrew/opt/postgresql@17/bin/psql"
PORT = (UV2 / "state" / "pg_port").read_text()
reset_at = int(time.time()) + 3 * 3600  # 모든 관측이 같은 reset 시각을 공유


def observe(pct):
    call("POST", f"{FAKE}/_ctl", {"token": tok, "mode": "ok", "five_hour": pct, "five_reset_at": reset_at, "seven_day": 30})
    t0 = time.time()
    call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids[name]]}, jwt())
    while time.time() - t0 < 60:
        r = next(a for a in call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]["accounts"] if a["name"] == name)
        w = {x["key"]: x["percent"] for x in r["windows"]}
        if w.get("five_hour") == pct and not r["refreshing"]:
            break
        time.sleep(0.3)
    print(f"+{time.time()-T0:5.0f}s observed five_hour={pct}% (snapshot shows {w.get('five_hour')}%)", flush=True)


def samples():
    q = (f"select extract(epoch from measured_at), windows::text from account_usage_samples where account_id='{ids[name]}' order by measured_at")
    out = subprocess.run([PSQL, "-h", "127.0.0.1", "-p", PORT, "-d", "ttakkari_uv2", "-At", "-F", "|", "-c", q], capture_output=True, text=True).stdout
    pts = []
    for line in out.strip().splitlines():
        at, win = line.split("|", 1)
        for w in json.loads(win):
            if w["key"] == "five_hour":
                pts.append(usage_store.Point(float(at), w["percent"], w.get("resets_at")))
    return pts


T0 = time.time()
n0 = len(samples())
for pct, wait in ((30, 65), (55, 5), (20, 65), (35, 335), (50, 0)):
    observe(pct)
    time.sleep(wait)
pts = samples()[n0:]
print("DB 샘플(상대초, percent):", [(round(p.at - T0), p.percent) for p in pts])
cur = usage_mod.Window("five_hour", "5시간", 50, reset_at)
print("burn_rate(%p/h) =", usage_store.burn_rate(pts, "five_hour", cur, time.time()), " (감소 이후 점만 사용돼야 함)")
print("감소 무시 시 단순 계산(첫->마지막) =", round((pts[-1].percent - pts[0].percent) / ((pts[-1].at - pts[0].at) / 3600), 1))
