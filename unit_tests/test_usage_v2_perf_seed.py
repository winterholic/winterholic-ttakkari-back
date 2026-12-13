"""The performance fixture must stay reproducible and must keep exercising every account state V2 distinguishes."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "perf"))
import usage_v2_seed as seed  # noqa: E402

NOW = 1_800_000_000.0


@pytest.fixture
def built(tmp_path):
    root = tmp_path.resolve()
    return root, seed.build(root, NOW, 2, 11)


def test_fixture_is_deterministic(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    a = seed.build((tmp_path / "a").resolve(), NOW, 2, 11)
    b = seed.build((tmp_path / "b").resolve(), NOW, 2, 11)
    assert [x.id for x in a[0]] == [x.id for x in b[0]]
    assert [(s.account_id, s.measured_at, s.windows) for s in a[1]] == [(s.account_id, s.measured_at, s.windows) for s in b[1]]


def test_fixture_covers_the_required_account_mix(built):
    _, (accounts, samples, health) = built
    assert len(accounts) == 20
    assert {a.engine for a in accounts} == {"claude", "codex", "antigravity"}
    assert {a.pool for a in accounts} == {"personal", "work"}
    assert sum(not a.enabled for a in accounts) == 2
    outcomes = {h.value["outcome"] for h in health}
    assert {"ok", "auth", "rate_limit", "timeout"} <= outcomes
    newest = {a.id: max(s.measured_at.timestamp() for s in samples if s.account_id == a.id) for a in accounts}
    ages = sorted(NOW - t for t in newest.values())
    assert ages[-1] > 24 * 3600 and any(2 * 3600 < age < 24 * 3600 for age in ages), "needs a critical and a delayed account"


def test_antigravity_accounts_have_a_ready_managed_profile(built):
    from ttakkari import antigravity_accounts as managed

    _, (accounts, samples, _) = built
    agy = [a for a in accounts if a.engine == "antigravity"]
    assert agy and all(managed.is_ready(a.config_dir) for a in agy)
    assert {s.source for s in samples if s.account_id in {a.id for a in agy}} == {"antigravity_cli"}


def test_roster_file_maps_every_config_dir_to_its_state(built):
    root, (accounts, _, _) = built
    states = json.loads((root / "roster.json").read_text())
    assert set(states) == {a.config_dir for a in accounts}
