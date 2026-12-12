"""Remote source observations are read-only and separate from plan judgments."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ttakkari.github.client import current_deadline
from ttakkari.github.errors import GithubError
from ttakkari.pms.source_check import check_sources


def response(ref, sha, *, stale=False):
    return SimpleNamespace(
        json=lambda: {"ref": ref, "object": {"type": "commit", "sha": sha}},
        stale=stale, cached=stale, fetched_at=datetime.now(UTC),
    )


def service(*responses):
    return SimpleNamespace(
        registry=SimpleNamespace(require=AsyncMock(return_value=SimpleNamespace(login="selected"))),
        client=SimpleNamespace(budget=15.0, get=AsyncMock(side_effect=responses)),
    )


@pytest.mark.asyncio
async def test_source_check_uses_exact_branch_and_explicit_account():
    svc = service(response("refs/heads/feature/one", "b" * 40),
                  response("refs/heads/main", "a" * 40))
    result = await check_sources(svc, "chosen", [
        {"source": "owner/repo@refs/heads/feature/one", "reviewed_commit": "a" * 40},
        {"source": "owner/repo@refs/heads/main", "reviewed_commit": "a" * 40},
        {"source": "component/local", "reviewed_commit": "c" * 40},
    ])
    assert [row["status"] for row in result] == ["revision_changed", "matches", "unsupported"]
    svc.registry.require.assert_awaited_once_with("chosen")
    assert svc.client.get.await_args_list[0].args == (
        "selected", "git_ref", "/repos/owner/repo/git/ref/heads/feature/one")
    assert svc.client.get.await_count == 2
    assert current_deadline.get() is None


@pytest.mark.asyncio
async def test_source_check_fails_closed_for_stale_wrong_ref_and_inaccessible_branch():
    svc = service(response("refs/heads/main", "a" * 40, stale=True),
                  response("refs/heads/other", "b" * 40),
                  GithubError("gh_forbidden"))
    result = await check_sources(svc, "chosen", [
        {"source": "owner/a@refs/heads/main", "reviewed_commit": "a" * 40},
        {"source": "owner/b@refs/heads/main", "reviewed_commit": "a" * 40},
        {"source": "owner/c@refs/heads/main", "reviewed_commit": None},
    ])
    assert [row["status"] for row in result] == ["unavailable"] * 3
    assert result[0]["stale"] is True
    assert result[1]["error_code"] == "gh_schema_changed"
    assert result[2]["error_code"] == "gh_forbidden"
