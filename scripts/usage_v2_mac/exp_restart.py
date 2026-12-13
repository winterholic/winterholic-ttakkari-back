"""재시작 복원. 사용: exp_restart.py before|after  (사이에 백엔드를 재시작한다). 시각은 절대 epoch 로 저장해 비교한다."""
import json
import sys
import time

phase = sys.argv[1]
sys.argv = ["ctl"]
exec(open(__file__.replace("exp_restart.py", "ctl.py")).read().rsplit("\nmain()", 1)[0])  # noqa: S102
state_file = UV2 / "state" / "restart_snapshot.json"
ids = {a["name"]: a["id"] for a in accounts()}
body = call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]
now = time.time()
cur = {}
for a in body["accounts"]:
    c = a.get("collection") or {}
    cur[a["name"]] = {k: c.get(k) for k in ("last_attempt_at", "next_due_at", "retry_not_before", "consecutive_failures", "outcome")}
    cur[a["name"]]["pending_request"] = a["refreshing"]
if phase == "before":
    call("POST", f"{FAKE}/_ctl", {"token": "tok-d", "mode": "429_ra", "retry_after": 240})
    call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids["acct-d"]]}, jwt())
    t0 = time.time()
    while time.time() - t0 < 40:
        d = next(a for a in call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]["accounts"] if a["name"] == "acct-d")
        c = d["collection"] or {}
        if c.get("outcome") == "rate_limit" and (c.get("last_attempt_at") or 0) > t0:
            break
        time.sleep(0.5)
    call("POST", f"{API}/api/accounts/usage/requests", {"ids": [ids["acct-d"]]}, jwt())  # Retry-After 중 대기시킬 요청
    time.sleep(1)
    body = call("GET", f"{API}/api/accounts/usage/snapshot", token=jwt())[1]
    cur = {}
    for a in body["accounts"]:
        c = a.get("collection") or {}
        cur[a["name"]] = {k: c.get(k) for k in ("last_attempt_at", "next_due_at", "retry_not_before", "consecutive_failures", "outcome")}
        cur[a["name"]]["pending_request"] = a["refreshing"]
    state_file.write_text(json.dumps({"saved_at": time.time(), "accounts": cur}))
    for n, v in cur.items():
        print(n, {k: (round(x - time.time(), 1) if k in ("next_due_at", "retry_not_before") and x else x) for k, x in v.items() if k != "last_attempt_at"})
else:
    prev = json.loads(state_file.read_text())["accounts"]
    for n, v in cur.items():
        p = prev.get(n)
        same = {k: (p[k] == v[k]) for k in ("next_due_at", "retry_not_before", "consecutive_failures", "outcome", "pending_request")} if p else None
        print(n, "복원 일치:", same, "| failures", v["consecutive_failures"], "| next_due in", None if not v["next_due_at"] else round(v["next_due_at"] - now, 1),
              "| retry_not_before in", None if not v["retry_not_before"] else round(v["retry_not_before"] - now, 1), "| pending", v["pending_request"])
