"""Isolated 20-account performance run for usage V2 (private PostgreSQL + fake providers).

    uv run python scripts/perf/run_usage_v2_perf.py --out /tmp/usage-v2-perf.json
    uv run python scripts/perf/run_usage_v2_perf.py --out ... --external-cmd 'node scripts/perf/usage-v2-perf.mjs' --external-cwd ../front

Phases: (1) collector off: idle baseline, then snapshot/cached/legacy latency. (2) collector on with production
code and fake providers: latency during the start-up burst, then a paced steady window while CPU/RSS is sampled.
(3) optional external command (browser run) while the collector-on server is up, backend sampled meanwhile.
Nothing here reads credentials or reaches a provider. Development numbers, not production numbers.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil

HERE = Path(__file__).resolve().parent
BACK = HERE.parent.parent
sys.path.insert(0, str(BACK / "tests"))
sys.path.insert(0, str(HERE))
PORT_DEFAULT = 18787
PASSWORD_ENV = "PERF_API_PASSWORD"


def pct(values: list[float], q: float) -> float:
    """Nearest-rank percentile."""
    s = sorted(values)
    return s[max(0, min(len(s) - 1, -(-int(q * len(s) * 1000) // 100000) - 1))] if s else float("nan")


def summarize(ms: list[float]) -> dict:
    return {"n": len(ms), "p50_ms": round(pct(ms, 50), 2), "p95_ms": round(pct(ms, 95), 2), "p99_ms": round(pct(ms, 99), 2),
            "mean_ms": round(statistics.fmean(ms), 2), "max_ms": round(max(ms), 2), "min_ms": round(min(ms), 2)} if ms else {"n": 0}


class Sampler:
    """CPU% (from cpu_times deltas, can exceed 100 on several cores) and RSS of a process tree, by role."""

    def __init__(self, roles: dict[str, int], interval: float) -> None:
        self.roles, self.interval = roles, interval
        self.rows: list[dict] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._prev: dict[int, tuple[float, float]] = {}

    def _tree(self, pid: int) -> list[psutil.Process]:
        try:
            root = psutil.Process(pid)
            return [root, *root.children(recursive=True)]
        except psutil.Error:
            return []

    def _run(self) -> None:
        while not self._stop.is_set():
            now = time.time()
            for role, pid in self.roles.items():
                cpu = 0.0
                rss = 0
                procs = self._tree(pid)
                for p in procs:
                    try:
                        t = p.cpu_times()
                        used = t.user + t.system
                        prev = self._prev.get(p.pid)
                        if prev and now > prev[0]:
                            cpu += 100 * (used - prev[1]) / (now - prev[0])
                        self._prev[p.pid] = (now, used)
                        rss += p.memory_info().rss
                    except psutil.Error:
                        continue
                if procs:
                    self.rows.append({"t": round(now, 2), "role": role, "cpu_pct": round(cpu, 1), "rss_mb": round(rss / 2**20, 1),
                                      "procs": len(procs)})
            self._stop.wait(self.interval)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def summary(self, role: str, since: float = 0.0, until: float = float("inf")) -> dict:
        rows = [r for r in self.rows if r["role"] == role and since <= r["t"] <= until and r["cpu_pct"] is not None]
        rows = rows[1:] if len(rows) > 1 else rows  # the first row has no CPU delta yet
        if not rows:
            return {"samples": 0}
        cpu, rss = [r["cpu_pct"] for r in rows], [r["rss_mb"] for r in rows]
        return {"samples": len(rows), "cpu_mean_pct": round(statistics.fmean(cpu), 1), "cpu_p95_pct": round(pct(cpu, 95), 1),
                "cpu_max_pct": max(cpu), "rss_first_mb": rss[0], "rss_last_mb": rss[-1], "rss_mean_mb": round(statistics.fmean(rss), 1),
                "rss_max_mb": max(rss)}


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def start_server(a, db_url: str, root: Path, collector: str) -> subprocess.Popen:
    cmd = [sys.executable, str(HERE / "usage_v2_perf_server.py"), "--port", str(a.port), "--database-url", db_url,
           "--root", str(root), "--collector", collector, "--poll-seconds", str(a.poll_seconds),
           "--cors-origin", f"http://127.0.0.1:{a.front_port}"]
    if a.accelerate:
        cmd.append("--accelerate")
    log = (root / f"server-{collector}.log").open("w")
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=BACK)
    deadline = time.time() + 120
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early ({proc.returncode}); see {root}/server-{collector}.log")
        try:
            if httpx.get(f"http://127.0.0.1:{a.port}/api/health", timeout=2).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("server did not become healthy in 120s")


def stop_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()


async def one(client: httpx.AsyncClient, path: str) -> tuple[float, int, int]:
    t = time.perf_counter()
    r = await client.get(path)
    return (time.perf_counter() - t) * 1000, r.status_code, len(r.content)


async def bench(base: str, token: str, path: str, n: int, concurrency: int, warmup: int = 20) -> dict:
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {token}"}, limits=limits, timeout=60) as c:
        for _ in range(warmup):
            await one(c, path)
        sem = asyncio.Semaphore(concurrency)
        results: list[tuple[float, int, int]] = []

        async def job() -> None:
            async with sem:
                results.append(await one(c, path))

        started = time.perf_counter()
        await asyncio.gather(*(job() for _ in range(n)))
        wall = time.perf_counter() - started
    bad = [r[1] for r in results if r[1] != 200]
    out = summarize([r[0] for r in results])
    out.update({"path": path, "concurrency": concurrency, "non_200": len(bad), "status_set": sorted(set(r[1] for r in results)),
                "rps": round(n / wall, 1), "body_bytes": results[0][2]})
    return out


async def paced(base: str, token: str, path: str, seconds: float, rps: float) -> dict:
    ms: list[float] = []
    bad = 0
    async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {token}"}, timeout=60) as c:
        end = time.time() + seconds
        nxt = time.time()
        while time.time() < end:
            lat, status, _ = await one(c, path)
            ms.append(lat)
            bad += status != 200
            nxt += 1 / rps
            await asyncio.sleep(max(0.0, nxt - time.time()))
    return {**summarize(ms), "path": path, "paced_rps": rps, "seconds": seconds, "non_200": bad}


def login(base: str) -> str:
    r = httpx.post(f"{base}/api/auth/login", json={"password": os.environ.get(PASSWORD_ENV) or __import__("usage_v2_seed").PASSWORD},
                   timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


def provider_reads(root: Path, since: float) -> dict:
    path = root / "provider_calls.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    rows = [r for r in rows if r["t"] >= since]
    by: dict[str, int] = {}
    for r in rows:
        by[r["engine"]] = by.get(r["engine"], 0) + 1
    return {"total": len(rows), "by_engine": by}


async def phases(a, base: str, db_url: str, root: Path, pg_pid: int, result: dict) -> None:
    from usage_v2_seed import seed
    cfg = root / "config"
    cfg.mkdir(exist_ok=True)
    due = (5, 60) if a.due_soon else (300, 1700)
    result["seed"] = await seed(db_url, cfg, due=due)
    snap, cached, legacy = "/api/accounts/usage/snapshot", "/api/accounts/usage/cached", "/api/accounts/usage"

    # Phase 1: collector off.
    srv = start_server(a, db_url, root, "off")
    sampler = Sampler({"backend": srv.pid, "postgres": pg_pid}, a.sample_interval)
    sampler.start()
    try:
        token = login(base)
        t0 = time.time()
        await asyncio.sleep(a.idle_seconds)
        result["collector_off_idle"] = {"backend": sampler.summary("backend", t0), "postgres": sampler.summary("postgres", t0)}
        t1 = time.time()
        off = {}
        for name, path in (("snapshot", snap), ("cached", cached)):
            off[f"{name}_c1"] = await bench(base, token, path, a.requests, 1)
            off[f"{name}_c8"] = await bench(base, token, path, a.requests, 8)
        off["legacy_usage_c1"] = await bench(base, token, legacy, min(a.requests, 200), 1, warmup=2)
        result["collector_off_latency"] = off
        result["collector_off_load"] = {"backend": sampler.summary("backend", t1), "postgres": sampler.summary("postgres", t1)}
    finally:
        sampler.stop()
        stop_server(srv)

    # Phase 2: collector on.
    (root / "provider_calls.jsonl").unlink(missing_ok=True)
    await seed(db_url, cfg, due=due)  # same starting history again
    started = time.time()
    srv = start_server(a, db_url, root, "on")
    server_ready_s = round(time.time() - started, 1)
    sampler = Sampler({"backend": srv.pid, "postgres": pg_pid}, a.sample_interval)
    sampler.start()
    try:
        token = login(base)
        t0 = time.time()
        on = {"server_ready_s": server_ready_s}
        # The collector's first reads are staggered over roughly the first minute, so measure that minute paced.
        on["startup_burst_snapshot_paced"] = await paced(base, token, snap, a.burst_seconds, 10)
        burst_end = time.time()
        on["startup_burst_window"] = {"seconds": round(burst_end - t0, 1), "provider_reads": provider_reads(root, t0)}
        for name, path in (("snapshot", snap), ("cached", cached)):
            on[f"{name}_c1"] = await bench(base, token, path, a.requests, 1)
            on[f"{name}_c8"] = await bench(base, token, path, a.requests, 8)
        steady0 = time.time()
        on["steady_snapshot_paced"] = await paced(base, token, snap, a.steady_seconds, 5)
        on["steady_window_provider_reads"] = provider_reads(root, steady0)
        # No requests at all: what the collector alone costs.
        quiet0 = time.time()
        await asyncio.sleep(a.quiet_seconds)
        quiet1 = time.time()
        on["quiet_window_provider_reads"] = {"seconds": round(quiet1 - quiet0, 1), **provider_reads(root, quiet0)}
        result["collector_on_load_quiet"] = {"backend": sampler.summary("backend", quiet0, quiet1),
                                             "postgres": sampler.summary("postgres", quiet0, quiet1)}
        async with httpx.AsyncClient(base_url=base, headers={"Authorization": f"Bearer {token}"}) as c:
            rows = (await c.get(snap)).json()["accounts"]
        tally: dict[str, dict[str, int]] = {"freshness": {}, "outcome": {}, "login": {}}
        for r in rows:
            tally["freshness"][r.get("freshness")] = tally["freshness"].get(r.get("freshness"), 0) + 1
            o = (r.get("collection") or {}).get("outcome")
            tally["outcome"][o] = tally["outcome"].get(o, 0) + 1
            tally["login"][r.get("login")] = tally["login"].get(r.get("login"), 0) + 1
        result["snapshot_shape"] = {"accounts": len(rows), "with_windows": sum(bool(r["windows"]) for r in rows), **tally}
        result["collector_on_latency"] = on
        result["collector_on_load_burst"] = {"backend": sampler.summary("backend", t0, burst_end),
                                             "postgres": sampler.summary("postgres", t0, burst_end)}
        result["collector_on_load_steady"] = {"backend": sampler.summary("backend", steady0),
                                              "postgres": sampler.summary("postgres", steady0)}
        result["collector_on_samples"] = [r for r in sampler.rows if r["t"] >= t0]
        # Phase 3: optional browser run against the same server.
        if a.external_cmd:
            ext0 = time.time()
            env = {**os.environ, "PERF_API_URL": base, PASSWORD_ENV: __import__("usage_v2_seed").PASSWORD,
                   "PERF_FRONT_PORT": str(a.front_port)}
            ext = subprocess.run(a.external_cmd, shell=True, cwd=a.external_cwd, env=env, capture_output=True, text=True)
            ext1 = time.time()
            result["external"] = {"cmd": a.external_cmd, "exit": ext.returncode, "stdout_tail": ext.stdout[-6000:],
                                  "stderr_tail": ext.stderr[-2000:], "window": [round(ext0, 2), round(ext1, 2)],
                                  "backend_during": sampler.summary("backend", ext0, ext1),
                                  "provider_reads": provider_reads(root, ext0)}
            result["collector_on_samples"] = [r for r in sampler.rows if r["t"] >= t0]
    finally:
        sampler.stop()
        stop_server(srv)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True)
    p.add_argument("--port", type=int, default=PORT_DEFAULT)
    p.add_argument("--front-port", type=int, default=18788)
    p.add_argument("--requests", type=int, default=600)
    p.add_argument("--poll-seconds", type=int, default=30)
    p.add_argument("--accelerate", action="store_true")
    p.add_argument("--sample-interval", type=float, default=2.0)
    p.add_argument("--idle-seconds", type=float, default=20.0)
    p.add_argument("--burst-seconds", type=float, default=60.0)
    p.add_argument("--due-soon", action="store_true",
                   help="Seed collector next_due_at 5-60s ahead instead of 5-28min, so the collector is busy for the whole run.")
    p.add_argument("--quiet-seconds", type=float, default=120.0)
    p.add_argument("--steady-seconds", type=float, default=120.0)
    p.add_argument("--external-cmd")
    p.add_argument("--external-cwd")
    p.add_argument("--keep", action="store_true", help="Leave the throwaway directory in place.")
    a = p.parse_args()
    if a.port in (8787, 8788, 8789):
        raise SystemExit("refusing a port that production may use")

    import pg_sandbox
    cluster = pg_sandbox.start_cluster()
    root = Path(tempfile.mkdtemp(prefix="ttk-usage-perf-")).resolve()
    result: dict = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "host": {"cpus": os.cpu_count(), "python": sys.version.split()[0],
                    "note": "development build, private PG (fsync off), fake providers, collector periods accelerated"
                    if a.accelerate else "private PG (fsync off), fake providers"},
                    "args": {k: v for k, v in vars(a).items() if k not in ("out",)}}
    try:
        db_url = cluster.create_database("ttakkari_perf")
        env = {**os.environ, "TTAKKARI_DATABASE_URL": db_url, "TTAKKARI_NO_ENV_FILE": "1"}
        t = time.time()
        run(["uv", "run", "--locked", "alembic", "upgrade", "head"], cwd=BACK, env=env)
        result["alembic_upgrade_s"] = round(time.time() - t, 1)
        pg_pid = int((cluster.folder / "data" / "postmaster.pid").read_text().splitlines()[0])
        asyncio.run(phases(a, f"http://127.0.0.1:{a.port}", db_url, root, pg_pid, result))
    finally:
        Path(a.out).write_text(json.dumps(result, indent=1, ensure_ascii=False))
        cluster.stop()
        if not a.keep:
            import shutil
            shutil.rmtree(root, ignore_errors=True)
    print(json.dumps({k: v for k, v in result.items() if k != "collector_on_samples"}, indent=1, ensure_ascii=False)[:12000])


if __name__ == "__main__":
    main()
