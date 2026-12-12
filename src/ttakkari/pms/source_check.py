"""Owner-requested GitHub ref observations, separate from agent-reported memory."""
from __future__ import annotations

import asyncio
from typing import Any

from ttakkari.github import targets
from ttakkari.github.client import current_deadline, under_deadline
from ttakkari.github.errors import GithubError
from ttakkari.github.service import GithubService


async def check_sources(svc: GithubService, account: str, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Share the existing GitHub explorer's account, cache, and deadline policy.
    token = current_deadline.set(asyncio.get_running_loop().time() + svc.client.budget)
    try:
        login = (await under_deadline(svc.registry.require(account))).login
        result = []
        for source in sources[:8]:
            name = source["source"]
            repo_ref = name.partition("@refs/heads/")
            if not repo_ref[1]:
                result.append({"source": name, "status": "unsupported"})
                continue
            owner, sep, repo = repo_ref[0].partition("/")
            if not sep:
                result.append({"source": name, "status": "unsupported"})
                continue
            try:
                owner, repo, ref = targets.owner(owner), targets.repo(repo), targets.ref(repo_ref[2])
                path = targets.path(ref)
                up = await svc.client.get(login, "git_ref",
                                          f"/repos/{owner}/{repo}/git/ref/heads/{targets.quote_path(path)}",
                                          ttl=0)
                raw = up.json()
                obj = raw.get("object") if isinstance(raw, dict) else None
                sha = obj.get("sha") if isinstance(obj, dict) else None
                if (not isinstance(raw, dict) or raw.get("ref") != f"refs/heads/{ref}"
                        or not isinstance(obj, dict) or obj.get("type") != "commit"
                        or not isinstance(sha, str) or not targets.SHA_RE.fullmatch(sha)):
                    raise GithubError("gh_schema_changed")
                sha = sha.lower()
                baseline = source.get("reviewed_commit")
                result.append({"source": name, "status": "unavailable" if up.stale else
                               "unreviewed" if baseline is None else
                               "matches" if baseline == sha else "revision_changed",
                               "commit": sha, "reviewed_commit": baseline,
                               "fetched_at": up.fetched_at.isoformat(), "stale": up.stale,
                               "cached": up.cached})
            except GithubError as exc:
                result.append({"source": name, "status": "unavailable", "error_code": exc.code})
        return result
    finally:
        current_deadline.reset(token)
