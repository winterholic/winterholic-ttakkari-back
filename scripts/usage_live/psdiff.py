"""ps 스냅샷: 격리 백엔드(pid 인자)의 자손 프로세스와 전역 codex/claude/agy 프로세스 수를 센다.
사용: psdiff.py <backend_pid> [label]. 운영 Run 의 claude 는 자손이 아니므로 '전역' 줄에만 들어간다.
"""
import re
import subprocess
import sys

root = int(sys.argv[1])
label = sys.argv[2] if len(sys.argv) > 2 else ""
rows = []
for line in subprocess.run(["ps", "-axo", "pid,ppid,etime,command"], capture_output=True, text=True).stdout.splitlines()[1:]:
    m = re.match(r"\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)", line)
    if m:
        rows.append((int(m[1]), int(m[2]), m[3], m[4]))
kids = {root}
changed = True
while changed:
    changed = False
    for pid, ppid, _, _ in rows:
        if ppid in kids and pid not in kids:
            kids.add(pid)
            changed = True
desc = [r for r in rows if r[0] in kids and r[0] != root]
pat = re.compile(r"(^|/)(codex|claude|agy|antigravity)( |$)|codex app-server|\bagy\b")
glob = [r for r in rows if pat.search(r[3].split(" -")[0]) and "grep" not in r[3] and "psdiff" not in r[3]]
print(f"[{label}] backend_descendants={len(desc)} global_cli={len(glob)}")
for pid, ppid, et, cmd in desc:
    print(f"  child pid={pid} ppid={ppid} etime={et} cmd={cmd[:70]}")
