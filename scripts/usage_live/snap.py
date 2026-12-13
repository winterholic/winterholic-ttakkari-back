"""config_dir 쓰기 감지용 스냅샷. 파일별 크기·mtime_ns·sha256(≤8MiB) 목록을 JSON 으로 저장하고, 두 스냅샷의 차이를 낸다.
토큰 원문은 읽어도 출력하지 않는다(해시만). 키체인은 비밀(-w)을 읽지 않고 항목 속성(mdat)만 본다.
사용: snap.py take <out.json> <dir>...   |   snap.py diff <a.json> <b.json>   |   snap.py keychain <claude_config_dir>...
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

CRED = {"auth.json", ".credentials.json", "config.toml", "profile.json", "settings.json", "config.json"}


def _mask(p: str) -> str:
    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", lambda m: m.group(0)[:8], p).replace(str(Path.home()), "~")


def take(dirs: list[str]) -> dict:
    out: dict[str, dict] = {}
    for d in dirs:
        root = Path(d)
        if not root.exists():
            out[_mask(d) + "/"] = {"missing": True}
            continue
        for dp, dn, fn in os.walk(root, followlinks=False):
            for name in fn:
                p = Path(dp, name)
                try:
                    st = p.lstat()
                    sha = None
                    if p.is_file() and not p.is_symlink() and st.st_size <= 8 << 20:
                        sha = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
                    out[_mask(str(p))] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha": sha}
                except OSError as e:
                    out[_mask(str(p))] = {"err": type(e).__name__}
    return out


def keychain_mdat(service: str) -> str | None:
    """비밀을 읽지 않는 속성 조회(-w 없음). mdat 줄만 돌려준다."""
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service], capture_output=True, text=True, timeout=15)
    m = re.search(r'"mdat"<timedate>=\S+\s+"([^"\\]*)', r.stdout)
    return m.group(1) if m else ("missing" if r.returncode else "unknown")


def diff(a: dict, b: dict) -> dict:
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    changed = sorted(k for k in set(a) & set(b) if a[k] != b[k])
    content = [k for k in changed if a[k].get("sha") != b[k].get("sha")]
    return {"added": added, "removed": removed, "mtime_or_size_changed": changed, "content_changed": content,
            "credential_files_content_changed": [k for k in content if os.path.basename(k) in {"auth.json", ".credentials.json"}]}


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "take":
        Path(sys.argv[2]).write_text(json.dumps(take(sys.argv[3:]), indent=0))
        print(f"files={len(json.loads(Path(sys.argv[2]).read_text()))}")
    elif cmd == "keychain":  # snap.py keychain <config_dir>... : 서비스명 해시 규칙은 runs/usage.py keychain_service 와 같다
        for d in sys.argv[2:]:
            print(_mask(d), keychain_mdat("Claude Code-credentials-" + hashlib.sha256(d.encode()).hexdigest()[:8]))
    elif cmd == "diff":
        d = diff(json.loads(Path(sys.argv[2]).read_text()), json.loads(Path(sys.argv[3]).read_text()))
        print(json.dumps({k: (v if len(v) <= 12 else v[:12] + [f"...+{len(v) - 12}"]) for k, v in d.items()}, indent=1, ensure_ascii=False))
        sys.exit(1 if d["credential_files_content_changed"] else 0)
