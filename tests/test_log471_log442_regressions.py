"""LOG-471(완료 저장 500)과 LOG-442(작업 보고 뒤 MissingGreenlet) 회귀 테스트.

원인: 저장하는 관측(run.observed)의 `passed` 키를 scrub 이 비밀 이름(`pass*`)으로 오인해 건수를 "[REDACTED]" 문자열로
바꿨고, 다음 완료 대조(check_claims)가 그 값을 합산하다 TypeError 를 냈다. 작업자 보고 경로에서는 같은 TypeError 가
cross_check 의 savepoint 롤백 뒤 만료된 run 을 읽어 MissingGreenlet 으로 번졌다."""
from __future__ import annotations

from uuid import UUID

import pytest
from goal_helpers import contract, lead, make_worker, new_run, put

from ttakkari.config import get_settings
from ttakkari.db import sessionmaker
from ttakkari.models import ChatSession, Run, RunStatus
from ttakkari.oplog.scrub import scrub_value
from ttakkari.orchestrator import observed
from ttakkari.runs import completion, events
from ttakkari.runs.manager import manager

TEST_EVENTS = [
    ("tool.call", {"name": "shell", "input": {"command": "pytest -q"}, "call_id": "t1"}),
    ("tool.result", {"call_id": "t1", "output": "209 passed in 3.1s", "exit_code": 0}),
]


@pytest.fixture(autouse=True)
def no_dispatch(monkeypatch):
    async def _noop(*args, **kwargs):
        return None
    monkeypatch.setattr(manager, "dispatch", _noop)


def test_scrub_keeps_test_counts_numeric():
    out = scrub_value({"passed": 209, "failed": 0, "password": "x", "api_token": "y"})
    assert out["passed"] == 209 and out["failed"] == 0
    assert out["password"] == "[REDACTED]" and out["api_token"] == "[REDACTED]"


@pytest.mark.parametrize("count", ["[REDACTED]", "209/442", "aa53ed1c", "209"])
async def test_check_claims_tolerates_non_int_passed_in_stored_observations(count):
    """이미 저장된 run.observed 에는 passed 가 문자열로 남아 있다. 합산이 터지지 않고 숫자로 읽을 수 있는 값만 쓴다."""
    tests = [{"target": "pytest:tests", "outcome": "passed", "passed": count, "run_id": "r1", "line": "x"},
             {"target": "pytest:tests2", "outcome": "passed", "passed": 5, "run_id": "r1", "line": "y"}]
    pool = observed.merge_pool([{"run_id": "r1", "calls": 2, "tests": tests, "commits": [{"sha": "aa53ed1c"}]}])
    res = await observed.check_claims("pytest -q 209/442 통과, 커밋 aa53ed1c, 5 passed", pool, [])
    assert isinstance(res["contradictions"], list)


async def test_complete_checkpoint_survives_persisted_observation(client, auth, make_dir):
    """작업 보고로 run.observed 가 저장된 뒤 manage_work status=complete 가 500 없이 저장된다."""
    sess, h = await lead(client, auth, make_dir)
    rid = await new_run(UUID(sess["id"]), status=RunStatus.succeeded, events=TEST_EVENTS)
    async with sessionmaker()() as db:  # 운영 경로: 종료 시 관측을 scrub 을 거쳐 이벤트로 남긴다
        run = await db.get(Run, rid)
        events.append(db, run, "run.observed", await observed.observe_run(db, run))
        await db.commit()
    req = {"id": "R1", "text": "회귀 시험", "status": "done",
           "evidence": "pytest -q: 209 passed, 커밋 aa53ed1c, 진행 209/442"}
    resp = await put(client, h, contract("검증", reqs=[req], status="complete"))
    assert resp.status_code == 200, resp.text


async def test_cross_check_failure_keeps_run_usable(client, auth, make_dir, monkeypatch):
    """cross_check 안에서 예외가 나도(savepoint 롤백) 보고·종료 경로가 만료된 run 을 읽다 MissingGreenlet 을 내면 안 된다."""
    sess, _h = await lead(client, auth, make_dir)
    monkeypatch.setattr(get_settings(), "worker_completion_contract", True)

    async def boom(*a, **k):
        raise TypeError("unsupported operand type(s) for +: 'int' and 'str'")
    monkeypatch.setattr(observed, "check_claims", boom)
    wid = await make_worker(UUID(sess["id"]))
    rid = await new_run(wid, status=RunStatus.succeeded, result_text="상태: 완료\n- 작업 완료, 209 passed", events=TEST_EVENTS)
    async with sessionmaker()() as db:
        run = await db.get(Run, rid)
        s = await db.get(ChatSession, wid)
        info = completion.annotate(s, run)
        assert info is not None
        await completion.cross_check(db, s, run, info)
        assert run.usage["completion"]["status"] == "완료"  # 롤백 뒤에도 lazy load 없이 읽힌다
        await completion.closure_run(db, s, run)
