"""작업 중(Run 실행 중) 계정의 수집 주기. 가짜 claude CLI 로 HOLD<n> Run 을 하나 띄우고 계정별 next_due-last_attempt 를 본다."""
import sys
import time

sys.argv = ["ctl"]
exec(open(__file__.replace("exp_busy.py", "ctl.py")).read().rsplit("\nmain()", 1)[0])  # noqa: S102
tok = jwt()
st, ws, _ = call("POST", f"{API}/api/workspaces", {"name": "ws1", "root_path": str(UV2 / "allowed" / "ws1"), "default_engine": "claude"}, tok)
if st != 201:
    ws = next(w for w in call("GET", f"{API}/api/workspaces", token=tok)[1] if w["name"] == "ws1")
_, sess, _ = call("POST", f"{API}/api/sessions", {"workspace_id": ws["id"]}, tok)
st, run, _ = call("POST", f"{API}/api/sessions/{sess['id']}/runs", {"prompt": "HOLD170 hello"}, tok)
print("run start:", st, {k: run.get(k) for k in ("id", "status", "account_id", "engine")})
acc_by_id = {a["id"]: a["name"] for a in accounts()}
t0 = time.time()
seen = {}
while time.time() - t0 < 200:
    r = call("GET", f"{API}/api/runs/{run['id']}", token=tok)[1]
    snap_ = call("GET", f"{API}/api/accounts/usage/snapshot", token=tok)[1]["accounts"]
    for a in snap_:
        c = a.get("collection") or {}
        key = c.get("last_attempt_at")
        if key and seen.get(a["name"]) != key:
            if a["name"] in seen:
                print(f"+{time.time()-t0:5.0f}s {a['name']}: 새 관측 next-last={c['next_due_at']-key:.0f}s run_status={r['status']} run_account={acc_by_id.get(r.get('account_id'))}")
            seen[a["name"]] = key
    if r["status"] in ("succeeded", "failed", "cancelled", "interrupted"):
        print(f"+{time.time()-t0:5.0f}s run {r['status']}")
        break
    time.sleep(2)
