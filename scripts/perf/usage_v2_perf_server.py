"""Run the real API in isolation with fake provider boundaries, for the usage V2 performance run.

Safety: the database, HOME, config roots and every provider binary are explicit throwaway values; the three provider
read functions are replaced by local fakes that sleep for a realistic latency and never touch the network, the macOS
keychain or a CLI. Everything above them (usage_for, caching, history sink, health persistence, collector, snapshot,
refresh queue) is the production code.

    uv run python scripts/perf/usage_v2_perf_server.py --port 18787 --database-url ... --root /tmp/x --collector on
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACK = HERE.parent.parent


def configure_environment(a: argparse.Namespace) -> None:
    root = Path(a.root)
    for sub in ("home", "allowed", "allowed/default-root", "allowed/default-docs", "allowed/games"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    fakes = BACK / "tests" / "fake_agents"
    os.environ.update({
        "HOME": str(root / "home"),
        "TTAKKARI_NO_ENV_FILE": "1", "TTAKKARI_ENV": "dev",
        "TTAKKARI_DATABASE_URL": a.database_url,
        "TTAKKARI_HOME": str(root / "home"),
        "TTAKKARI_ALLOWED_ROOTS": json.dumps([str(root / "allowed")]),
        "TTAKKARI_DEFAULT_WORKSPACE_ROOT": str(root / "allowed" / "default-root"),
        "TTAKKARI_GAMES_ROOT": str(root / "allowed" / "games"),
        "TTAKKARI_CONTEXT_SOURCE_ROOTS": json.dumps([str(root / "allowed")]),
        "TTAKKARI_DEFAULT_WRITABLE_ROOTS": json.dumps([str(root / "allowed" / "default-docs")]),
        "TTAKKARI_JWT_SECRET": a.jwt_secret,
        "TTAKKARI_CORS_ORIGINS": json.dumps(a.cors_origin),
        "TTAKKARI_CLAUDE_BIN": str(fakes / "fake_claude.py"),
        "TTAKKARI_CODEX_BIN": str(fakes / "fake_codex.py"),
        "TTAKKARI_ANTIGRAVITY_BIN": "/nonexistent/agy",
        "TTAKKARI_ANTIGRAVITY_MODEL_PROBE": "false",
        "TTAKKARI_USAGE_POLL_SECONDS": str(a.poll_seconds if a.collector == "on" else 0),
        "TTAKKARI_USAGE_POLL_BUSY_SECONDS": str(max(10, a.poll_seconds // 2)),
        # Every unrelated background worker stays off, as in the integration test environment.
        "TTAKKARI_REMINDER_SCAN_SECONDS": "0", "TTAKKARI_RESOURCE_SAMPLE_SECONDS": "0",
        "TTAKKARI_LEAD_ARCHIVE_SCAN_SECONDS": "0", "TTAKKARI_OPS_LOG_SYNC_SECONDS": "0",
        "TTAKKARI_CLOVANOTE_POLL_SECONDS": "0", "TTAKKARI_KB_REPAIR_INTERVAL_SECONDS": "0",
        "TTAKKARI_KB_SEMANTIC_ENABLED": "false", "TTAKKARI_KB_L2_ADAPTER": "disabled",
        "TTAKKARI_COLLECTOR_CONTROL_ENABLED": "false", "TTAKKARI_GAME_AUTO_BUILD": "false",
        "TTAKKARI_DESK_WARM_POOL": "false", "TTAKKARI_DESK_QWEN_ENABLED": "false",
        "TTAKKARI_CONTEXT_EMBEDDER": "hash", "TTAKKARI_PDF_OCR": "off",
        "TTAKKARI_LOCAL_STT_MODEL_PATH": str(root / "missing-model"),
    })
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        os.environ.pop(var, None)
    sys.path.insert(0, str(HERE))
    sys.path.insert(0, str(BACK / "src"))


def install_fake_providers(a: argparse.Namespace) -> dict:
    """Replace the three provider reads. State per account comes from the seed roster via the config_dir name."""
    import asyncio

    from usage_v2_seed import windows_at
    from ttakkari.runs import subscription_monitor, usage

    rng = random.Random(7)
    calls = {"claude": 0, "codex": 0, "antigravity": 0}
    roster = Path(a.root).resolve() / "config" / "roster.json"
    states = json.loads(roster.read_text())  # written by the seed: config_dir -> state

    log_path = Path(a.root) / "provider_calls.jsonl"

    async def fake(engine: str, config_dir: str | None) -> usage.Usage:
        calls[engine] += 1
        delay = rng.lognormvariate(-1.6, 0.5) * a.latency_scale  # median ~0.2s, tail ~0.6s
        state = states.get(config_dir or "", "ok")
        with log_path.open("a") as f:  # one line per fake provider read, for counting collector activity
            f.write(json.dumps({"t": round(time.time(), 3), "engine": engine, "state": state, "delay": round(delay, 3)}) + "\n")
        await asyncio.sleep(delay)
        if state == "auth":
            return usage.Usage(error="로그인 토큰을 찾지 못했어요", login="missing")
        if state == "rate_limit":
            return usage.Usage(error="429 rate_limit", retry_after_seconds=45.0)
        if state == "timeout":
            return usage.Usage(error="사용량 조회 timeout")
        now = time.time()
        level = {"high": 95, "limited": 100}.get(state, 40)
        ws = [usage.Window(w["key"], w["label"], w["percent"], w["resets_at"], w["remaining_percent"])
              for w in windows_at(engine, now, level)]
        source = "antigravity_cli" if engine == "antigravity" else "api"
        return usage.Usage(windows=ws, source=source, plan="synthetic", updated_at=now, login="ok")

    async def claude(config_dir: str | None = None):
        return await fake("claude", config_dir)

    async def antigravity(config_dir: str | None = None):
        return await fake("antigravity", config_dir)

    async def codex(config_dir: str | None, *, binary: str | None = None, refresh_token: bool = False):
        return await fake("codex", config_dir)

    usage._fetch_claude, usage._fetch_antigravity, subscription_monitor.read_usage = claude, antigravity, codex
    return calls


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--database-url", required=True)
    p.add_argument("--root", required=True)
    p.add_argument("--collector", choices=("on", "off"), default="off")
    p.add_argument("--poll-seconds", type=int, default=30, help="Idle collector period (production default is 300).")
    p.add_argument("--accelerate", action="store_true", help="Also shorten the Codex 30m/5m periods (stress run).")
    p.add_argument("--latency-scale", type=float, default=1.0)
    p.add_argument("--jwt-secret", default="perf-secret-perf-secret-perf-secret-0123456789")
    p.add_argument("--cors-origin", action="append", default=["http://127.0.0.1:18788"])
    a = p.parse_args()
    if a.port in (8787, 8788, 8789):
        raise SystemExit("refusing a port that production may use")
    configure_environment(a)
    install_fake_providers(a)
    if a.accelerate:
        from ttakkari.runs import usage_collector
        usage_collector.CODEX_IDLE_SECONDS, usage_collector.CODEX_BUSY_SECONDS = 60.0, 30.0
    import uvicorn

    from ttakkari.main import app
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
