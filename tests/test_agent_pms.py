"""PMS는 사용자를 대신해 에이전트가 관리한다. 기존 작업 트리 규칙을 그대로 적용한다."""
from __future__ import annotations

import json
import uuid

from ttakkari.orchestrator.runtime import issue_token


async def agent(client, auth, make_dir, *, pool="personal"):
    ws = (await client.post("/api/workspaces", json={"name": "pms", "root_path": str(make_dir())}, headers=auth)).json()
    session = (await client.post("/api/sessions", json={"workspace_id": ws["id"], "pool": pool}, headers=auth)).json()
    return {"Authorization": f"Bearer {issue_token(uuid.UUID(session['id']))}"}


async def call(client, headers, operation, *, project_id=None, item_id=None, data=None):
    r = await client.post("/api/agent/pms", headers=headers,
                          json={"operation": operation, "project_id": project_id, "item_id": item_id, "data": data or {}})
    assert r.status_code == 200, r.text
    return r.json()


async def test_agent_manages_projects_tree_dependencies_milestones_and_notes(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    p = await call(client, h, "create_project", data={"name": "에이전트 확장 기획", "phases": ["조사"]})
    pid = p["id"]
    assert (await call(client, h, "get_project", project_id=pid))["name"] == p["name"]
    assert any(x["id"] == pid for x in (await call(client, h, "list_projects"))["projects"])
    assert (await call(client, h, "update_project", project_id=pid, data={"status": "active"}))["status"] == "active"
    root = (await call(client, h, "list_tasks", project_id=pid))["tasks"][0]
    a = (await call(client, h, "create_task", project_id=pid, data={"title": "API 조사", "parent_id": root["id"]}))["task"]
    b = (await call(client, h, "create_task", project_id=pid,
                    data={"title": "PoC", "parent_id": root["id"], "predecessors": [a["id"]]}))["task"]
    assert b["depth"] == 1 and b["predecessors"] == [a["id"]]
    assert (await call(client, h, "update_task", item_id=a["id"], data={"status": "done"}))["task"]["progress"] == 100
    moved = await call(client, h, "move_task", item_id=b["id"], data={"parent_id": None, "index": 0})
    assert "tasks" not in moved and moved["task"]["depth"] == 0
    m = await call(client, h, "create_milestone", project_id=pid, data={"title": "검토", "due_date": "2026-12-01"})
    assert (await call(client, h, "update_milestone", item_id=m["id"], data={"done": True}))["done"]
    assert len((await call(client, h, "list_milestones", project_id=pid))["milestones"]) == 1
    n = await call(client, h, "create_note", project_id=pid, data={"title": "불확실성", "kind": "risk", "task_id": b["id"]})
    assert (await call(client, h, "update_note", item_id=n["id"], data={"status": "resolved"}))["status"] == "resolved"
    assert len((await call(client, h, "list_notes", project_id=pid))["notes"]) == 1
    assert isinstance(await call(client, h, "dashboard", project_id=pid), dict)
    for op, ident in [("delete_note", n["id"]), ("delete_milestone", m["id"]), ("delete_task", a["id"])]:
        await call(client, h, op, item_id=ident)
    await call(client, h, "delete_project", project_id=pid)
    assert not (await call(client, h, "list_projects"))["projects"]


async def test_agent_pms_keeps_existing_validation_and_rejects_unsupported_operations(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    p = await call(client, h, "create_project", data={"name": "x"})
    a = (await call(client, h, "create_task", project_id=p["id"], data={"title": "a"}))["task"]
    b = (await call(client, h, "create_task", project_id=p["id"], data={"title": "b", "predecessors": [a["id"]]}))["task"]
    r = await client.post("/api/agent/pms", headers=h, json={"operation": "update_task", "item_id": a["id"], "data": {"predecessors": [b["id"]]}})
    assert r.status_code == 422
    for body in [{"operation": "create_task", "project_id": p["id"], "data": {"title": "bad", "parent_id": str(uuid.uuid4())}},
                 {"operation": "create_project", "data": {"name": "bad", "unknown_option": True}},
                 {"operation": "create_task", "data": {"title": "missing project"}},
                 {"operation": "run_shell", "data": {} }]:
        assert (await client.post("/api/agent/pms", headers=h, json=body)).status_code in (404, 422)
    assert len((await call(client, h, "list_tasks", project_id=p["id"]))["tasks"]) == 2


async def test_agent_pms_work_scope_and_token_boundaries(client, auth, make_dir):
    personal = (await client.post("/api/pms/projects", headers=auth, json={"name": "개인", "scope": "personal"})).json()
    h = await agent(client, auth, make_dir, pool="work")
    work = await call(client, h, "create_project", data={"name": "회사", "scope": "work"})
    assert {p["id"] for p in (await call(client, h, "list_projects"))["projects"]} == {work["id"], personal["id"]}
    assert (await call(client, h, "get_project", project_id=personal["id"]))["id"] == personal["id"]
    assert (await call(client, h, "update_project", project_id=work["id"], data={"scope": "personal"}))["scope"] == "personal"
    # New records retain the work display default; explicit personal classification is allowed.
    default = await call(client, h, "create_project", data={"name": "default work"})
    assert default["scope"] == "work"
    explicit = await call(client, h, "create_project", data={"name": "explicit personal", "scope": "personal"})
    assert explicit["scope"] == "personal"
    for headers in ({}, auth):
        assert (await client.post("/api/agent/pms", headers=headers, json={"operation": "list_projects"})).status_code == 401
    for kind, create in (("task", {"title": "개인 작업"}),
                         ("milestone", {"title": "개인 마일스톤", "due_date": "2026-12-01"}),
                         ("note", {"title": "개인 이슈"})):
        segment = {"task": "tasks", "milestone": "milestones", "note": "notes"}[kind]
        saved = (await client.post(f"/api/pms/projects/{personal['id']}/{segment}", headers=auth, json=create)).json()
        ident = saved["task"]["id"] if kind == "task" else saved["id"]
        for action in ("update", "delete"):
            r = await client.post("/api/agent/pms", headers=h,
                                  json={"operation": f"{action}_{kind}", "item_id": ident, "data": {}})
            assert r.status_code == 200, r.text


def test_codex_pms_management_is_preapproved_without_mislabeling_writes(make_dir):
    from ttakkari.agents.base import LaunchSpec
    from ttakkari.agents.codex import CodexAdapter
    from ttakkari.orchestrator.tool_policy import READ_ONLY_TOOLS

    root = make_dir()
    spec = LaunchSpec(cwd=root, prompt="PMS 관리", engine_session_id=None, model=None, effort=None,
                      outbox=root, write_roots=[root], system_note="",
                      mcp_servers={"ttakkari": {"command": "python", "args": [], "env": {}}})
    import tomllib

    adapter = CodexAdapter()
    home = make_dir()
    try:
        argv = adapter.build_command(spec, {"CODEX_HOME": str(home), "TTAKKARI_RUN_ID": "pms"})
        assert not any("TTK_ORCH_TOKEN" in a for a in argv)
        cfg = tomllib.loads((home / f"{argv[argv.index('-p') + 1]}.config.toml").read_text())
        tools = cfg["mcp_servers"]["ttakkari"]["tools"]
        for name in ("manage_pms", "create_pms_task", "list_pms_projects"):
            assert tools[name]["approval_mode"] == "approve", name
    finally:
        adapter.cleanup(spec)
    assert "manage_pms" not in READ_ONLY_TOOLS and "create_pms_task" not in READ_ONLY_TOOLS


async def _tree(client, h, pid):
    """1 / 1.1(1.1.1, 1.1.2) / 1.2 , 2 / 2.1 , 3 — 하위가 있는 작업과 말단이 섞인 8개 작업."""
    async def add(title, parent=None, **data):
        d = {"title": title, "parent_id": parent, **data}
        return (await call(client, h, "create_task", project_id=pid, data=d))["task"]["id"]

    a = await add("설계")
    a1 = await add("API 설계", a, description="긴 본문 " * 50)
    a11 = await add("스키마", a1, status="done")
    a12 = await add("엔드포인트", a1, status="doing", progress=40)
    a2 = await add("DB 설계", a)
    b = await add("구현")
    b1 = await add("API 구현", b)
    c = await add("배포")
    return {"a": a, "a1": a1, "a11": a11, "a12": a12, "a2": a2, "b": b, "b1": b1, "c": c}


async def _list(client, h, pid, **data):
    return await call(client, h, "list_tasks", project_id=pid, data=data)


async def test_list_tasks_defaults_to_compact_first_page_with_paging_info(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "큰 프로젝트"}))["id"]
    ids = await _tree(client, h, pid)
    r = await _list(client, h, pid)
    assert r["compact"] is True and r["total"] == r["project_total"] == r["returned"] == 8
    assert r["has_more"] is False and r["next_offset"] is None and r["offset"] == 0 and r["limit"] == 50
    first = r["tasks"][0]
    assert set(first) == {"id", "wbs", "title", "status", "progress", "parent_id", "child_count"}
    assert first == {"id": ids["a"], "wbs": "1", "title": "설계", "status": "doing", "progress": first["progress"],
                     "parent_id": None, "child_count": 2}
    assert [t["wbs"] for t in r["tasks"]] == ["1", "1.1", "1.1.1", "1.1.2", "1.2", "2", "2.1", "3"]
    by = {t["id"]: t for t in r["tasks"]}
    assert by[ids["a1"]]["child_count"] == 2 and by[ids["a1"]]["parent_id"] == ids["a"]
    assert by[ids["c"]]["child_count"] == 0
    assert "description" not in first


async def test_list_tasks_full_mode_is_explicit_and_bounded(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "전체"}))["id"]
    ids = await _tree(client, h, pid)
    r = await _list(client, h, pid, compact=False, parent_id=ids["a"])
    assert r["compact"] is False and r["limit"] == 25
    node = next(t for t in r["tasks"] if t["id"] == ids["a1"])
    assert node["description"].startswith("긴 본문") and {"priority", "assignee", "predecessors", "start_date"} <= set(node)
    full_all = (await client.get(f"/api/pms/projects/{pid}/tasks", headers=auth)).json()["tasks"]
    again = (await _list(client, h, pid, compact=False))["tasks"]
    assert [t["id"] for t in again] == [t["id"] for t in full_all]
    r = await client.post("/api/agent/pms", headers=h, json={"operation": "list_tasks", "project_id": pid,
                                                              "data": {"compact": False, "limit": 26}})
    assert r.status_code == 422 and r.json()["code"] == "limit_too_large"
    assert (await _list(client, h, pid, compact=False, limit=25))["limit"] == 25


async def test_list_tasks_filters_and_combinations_keep_wbs_and_rollup(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "필터"}))["id"]
    ids = await _tree(client, h, pid)

    def wbs(r):
        return [t["wbs"] for t in r["tasks"]]

    assert wbs(await _list(client, h, pid, parent_id=ids["a"])) == ["1.1", "1.2"]  # 손자는 제외
    assert wbs(await _list(client, h, pid, parent_id=ids["a1"])) == ["1.1.1", "1.1.2"]
    assert (await _list(client, h, pid, parent_id=ids["c"]))["tasks"] == []
    assert wbs(await _list(client, h, pid, depth=0)) == ["1", "2", "3"]
    assert wbs(await _list(client, h, pid, depth=2)) == ["1.1.1", "1.1.2"]
    assert wbs(await _list(client, h, pid, max_depth=1)) == ["1", "1.1", "1.2", "2", "2.1", "3"]
    assert wbs(await _list(client, h, pid, depth=1, max_depth=0)) == []
    assert wbs(await _list(client, h, pid, status="done")) == ["1.1.1"]
    assert wbs(await _list(client, h, pid, status="doing")) == ["1", "1.1", "1.1.2"]  # 집계 상태 기준
    assert wbs(await _list(client, h, pid, q="api")) == ["1.1", "2.1"]  # 대소문자 무시
    assert wbs(await _list(client, h, pid, q=" 설계 ")) == ["1", "1.1", "1.2"]
    assert wbs(await _list(client, h, pid, q="없는제목")) == []
    # 조합은 AND, total 은 필터 후 개수, project_total 은 전체
    r = await _list(client, h, pid, parent_id=ids["a"], status="doing", q="api")
    assert wbs(r) == ["1.1"] and r["total"] == 1 and r["project_total"] == 8
    assert wbs(await _list(client, h, pid, max_depth=1, status="todo", q="구현")) == ["2", "2.1"]
    # 필터가 번호·집계를 바꾸지 않는다
    sub = (await _list(client, h, pid, parent_id=ids["a1"]))["tasks"][1]
    assert sub["wbs"] == "1.1.2" and sub["progress"] == 40
    full = {t["id"]: t for t in (await _list(client, h, pid))["tasks"]}
    assert full[ids["a1"]]["progress"] == 70  # 말단 100 과 40 의 평균


async def test_list_tasks_pagination_boundaries(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "페이지"}))["id"]
    await _tree(client, h, pid)
    seen, offset, pages = [], 0, 0
    while True:
        r = await _list(client, h, pid, limit=3, offset=offset)
        pages += 1
        seen += [t["wbs"] for t in r["tasks"]]
        assert r["returned"] == len(r["tasks"]) and r["total"] == 8
        if not r["has_more"]:
            assert r["next_offset"] is None
            break
        assert r["next_offset"] == offset + 3
        offset = r["next_offset"]
    assert pages == 3 and seen == ["1", "1.1", "1.1.1", "1.1.2", "1.2", "2", "2.1", "3"]
    exact = await _list(client, h, pid, limit=8)  # 정확히 맞는 경계: 다음 쪽 없음
    assert exact["returned"] == 8 and exact["has_more"] is False and exact["next_offset"] is None
    assert (await _list(client, h, pid, limit=7))["next_offset"] == 7
    past = await _list(client, h, pid, offset=8)
    assert past["tasks"] == [] and past["has_more"] is False and past["total"] == 8
    assert (await _list(client, h, pid, offset=999))["tasks"] == []
    filtered = await _list(client, h, pid, max_depth=1, limit=4)
    assert filtered["total"] == 6 and filtered["has_more"] and filtered["next_offset"] == 4
    assert [t["wbs"] for t in (await _list(client, h, pid, max_depth=1, limit=4, offset=4))["tasks"]] == ["2.1", "3"]
    for bad in ({"limit": 0}, {"limit": 201}, {"offset": -1}, {"depth": -1}, {"depth": 8}, {"status": "nope"},
                {"compact": "maybe"}, {"unknown": 1}, {"parent_id": "not-a-uuid"}, {"q": "x" * 201}):
        r = await client.post("/api/agent/pms", headers=h, json={"operation": "list_tasks", "project_id": pid, "data": bad})
        assert r.status_code == 422, bad


async def test_list_tasks_default_page_caps_large_projects_and_stays_small(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "대형"}))["id"]
    for i in range(60):
        await call(client, h, "create_task", project_id=pid, data={"title": f"작업 {i:02d} " + "가" * 20, "description": "본문 " * 500})
    r = await call(client, h, "list_tasks", project_id=pid)
    # 50개 쪽이어도 6,000자 상한이 먼저 걸리면 뒤를 덜고 next_offset 으로 이어 읽게 한다.
    assert len(json.dumps(r, ensure_ascii=False)) <= 6000
    assert r["total"] == 60 and r["has_more"] and r["truncated"] and r["next_offset"] == r["returned"] < 50
    seen, page = [], r
    while True:
        seen += [t["id"] for t in page["tasks"]]
        if not page["has_more"]:
            break
        page = await _list(client, h, pid, offset=page["next_offset"])
        assert len(json.dumps(page, ensure_ascii=False)) <= 6000
    assert len(seen) == len(set(seen)) == 60


async def test_list_tasks_max_chars_bounds_and_full_mode_with_huge_descriptions(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "본문 큰 프로젝트"}))["id"]
    for i in range(5):
        await call(client, h, "create_task", project_id=pid, data={"title": f"작업 {i}", "description": "가" * 20_000})
    full = await _list(client, h, pid, compact=False, limit=25, max_chars=16000)
    assert len(json.dumps(full, ensure_ascii=False)) <= 16000 and full["returned"] >= 1
    default = await _list(client, h, pid, compact=False)
    assert len(json.dumps(default, ensure_ascii=False)) <= 6000
    for bad in (499, 16001):
        r = await client.post("/api/agent/pms", headers=h, json={"operation": "list_tasks", "project_id": pid,
                                                                  "data": {"max_chars": bad}})
        assert r.status_code == 422


async def test_task_writes_return_small_summary_not_whole_tree(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "쓰기 요약"}))["id"]
    parent = (await call(client, h, "create_task", project_id=pid, data={"title": "상위"}))["task"]
    mid = (await call(client, h, "create_task", project_id=pid, data={"title": "중간", "parent_id": parent["id"]}))["task"]
    for i in range(80):
        await call(client, h, "create_task", project_id=pid, data={"title": f"형제 {i} " + "나" * 30, "description": "본문 " * 500})
    leaf = await call(client, h, "create_task", project_id=pid,
                      data={"title": "말단", "parent_id": mid["id"], "description": "설명 " * 2000})
    assert set(leaf) == {"task", "ancestors", "project", "hint"}
    assert "tasks" not in leaf and "description" not in leaf["task"] and leaf["task"]["description_length"] == 6000
    assert [a["id"] for a in leaf["ancestors"]] == [parent["id"], mid["id"]]
    assert leaf["project"]["task_total"] == 83 and leaf["project"]["counts"]["total"] == 81

    upd = await call(client, h, "update_task", item_id=leaf["task"]["id"], data={"status": "done"})
    assert upd["task"]["progress"] == 100 and [a["status"] for a in upd["ancestors"]] == ["done", "done"]
    assert upd["project"]["counts"]["done"] == 1

    moved = await call(client, h, "move_task", item_id=leaf["task"]["id"], data={"parent_id": parent["id"]})
    assert moved["task"]["parent_id"] == parent["id"]
    assert {a["id"] for a in moved["ancestors"]} == {parent["id"], mid["id"]}  # 새 경로와 떠난 경로 모두

    gone = await call(client, h, "delete_task", item_id=mid["id"])
    assert gone["removed"] == 1 and gone["deleted_id"] == mid["id"] and "task" not in gone
    assert [a["id"] for a in gone["ancestors"]] == [parent["id"]]
    for r in (leaf, upd, moved, gone):
        assert len(json.dumps(r, ensure_ascii=False)) < 3000


async def test_task_write_summary_respects_project_and_work_scope(client, auth, make_dir):
    personal = await agent(client, auth, make_dir)
    work = await agent(client, auth, make_dir, pool="work")
    p = (await call(client, personal, "create_project", data={"name": "개인"}))["id"]
    task = (await call(client, personal, "create_task", project_id=p, data={"title": "t"}))["task"]
    for op, kw in (("update_task", {"item_id": task["id"], "data": {"title": "x"}}),
                   ("move_task", {"item_id": task["id"], "data": {"parent_id": None}}),
                   ("delete_task", {"item_id": task["id"]}), ("create_task", {"project_id": p, "data": {"title": "y"}})):
        r = await client.post("/api/agent/pms", headers=work, json={"operation": op, **kw})
        assert r.status_code == 200, r.text


async def test_list_tasks_filters_respect_project_and_work_scope(client, auth, make_dir):
    personal = (await client.post("/api/pms/projects", headers=auth, json={"name": "개인", "scope": "personal"})).json()
    p_task = (await client.post(f"/api/pms/projects/{personal['id']}/tasks", headers=auth, json={"title": "개인 작업"})).json()["task"]
    h = await agent(client, auth, make_dir, pool="work")
    work = await call(client, h, "create_project", data={"name": "회사", "scope": "work"})
    w_task = (await call(client, h, "create_task", project_id=work["id"], data={"title": "회사 작업"}))["task"]
    # Both session groups can query the owner's personal project
    for data in ({}, {"q": "개인"}, {"parent_id": p_task["id"]}, {"compact": False}, {"limit": 1, "offset": 0}):
        r = await client.post("/api/agent/pms", headers=h, json={"operation": "list_tasks", "project_id": personal["id"], "data": data})
        assert r.status_code == 200, (data, r.text)
    # 개인 프로젝트의 작업 id 를 회사 프로젝트의 parent_id 로 써도 내용이 새지 않는다
    r = await client.post("/api/agent/pms", headers=h, json={"operation": "list_tasks", "project_id": work["id"],
                                                              "data": {"parent_id": p_task["id"]}})
    assert r.status_code == 404 and "개인 작업" not in r.text
    ok = await _list(client, h, work["id"], q="작업")
    assert [t["id"] for t in ok["tasks"]] == [w_task["id"]]
    # personal 세션은 work 프로젝트도 읽을 수 있다(기존 정책)
    hp = await agent(client, auth, make_dir)
    assert (await _list(client, hp, work["id"]))["total"] == 1
    assert (await _list(client, hp, personal["id"], q="개인"))["total"] == 1


async def test_reasoned_retirement_preserves_note_and_does_not_fake_completion(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "adaptive"}))["id"]
    a = (await call(client, h, "create_task", project_id=pid,
                    data={"title": "old approach", "description": "original scope"}))["task"]
    b = (await call(client, h, "create_task", project_id=pid,
                    data={"title": "replacement", "predecessors": [a["id"]]}))["task"]
    request = {"operation": "delete_task", "item_id": a["id"],
               "data": {"retirement_reason": "common cause fixed elsewhere"}}
    rejected = await client.post("/api/agent/pms", headers=h, json=request)
    assert rejected.status_code == 422
    assert not (await call(client, h, "list_notes", project_id=pid))["notes"]
    await call(client, h, "update_task", item_id=b["id"], data={"predecessors": []})
    result = await call(client, h, "delete_task", item_id=a["id"], data=request["data"])
    assert result["removed"] == 1 and result["retirement_note_id"]
    tasks = (await call(client, h, "list_tasks", project_id=pid))["tasks"]
    assert [t["id"] for t in tasks] == [b["id"]]
    assert tasks[0]["status"] == "todo"
    notes = (await call(client, h, "list_notes", project_id=pid))["notes"]
    assert len(notes) == 1 and notes[0]["id"] == result["retirement_note_id"]
    assert notes[0]["kind"] == "note" and notes[0]["status"] == "resolved"
    assert a["id"] in notes[0]["body"] and "original scope" in notes[0]["body"]
    await call(client, h, "update_task", item_id=b["id"], data={"status": "done"})
    rejected = await client.post("/api/agent/pms", headers=h, json={**request, "item_id": b["id"]})
    assert rejected.status_code == 422
    assert len((await call(client, h, "list_tasks", project_id=pid))["tasks"]) == 1


async def test_adaptive_plan_review_and_atomic_consolidation(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "adaptive plan"}))["id"]

    async def add(title, predecessors=()):
        return (await call(client, h, "create_task", project_id=pid,
                           data={"title": title, "predecessors": list(predecessors)}))["task"]["id"]

    prereq = await add("shared prerequisite")
    a = await add("old A", [prereq])
    b = await add("old B", [a])
    replacement = await add("shared fix")
    downstream = await add("integration", [b])
    snap = await call(client, h, "plan_snapshot", project_id=pid)
    assert snap["health"] == "unreviewed"
    review = await call(client, h, "revise_plan", project_id=pid,
                        data={"revision": snap["revision"], "reason": "inspected current code"})
    assert review["health"] == "reviewed"
    assert review["revision"] == snap["revision"]

    await call(client, h, "update_task", item_id=a, data={"progress": 25})
    progress = await call(client, h, "plan_snapshot", project_id=pid)
    assert progress["health"] == "reviewed"
    assert progress["plan_revision"] == snap["plan_revision"]
    assert progress["revision"] != snap["revision"]
    body = {"revision": snap["revision"], "reason": "common cause", "retire_ids": [a, b],
            "replacement_id": replacement, "evidence": "shared implementation path"}
    response = await client.post("/api/agent/pms", headers=h,
                                 json={"operation": "revise_plan", "project_id": pid, "data": body})
    assert response.status_code == 409
    assert len((await call(client, h, "list_tasks", project_id=pid))["tasks"]) == 5

    changed = await call(client, h, "revise_plan", project_id=pid,
                         data={**body, "revision": progress["revision"]})
    assert changed["health"] == "reviewed" and changed["task_total"] == 3
    tasks = {t["id"]: t for t in (await call(client, h, "list_tasks", project_id=pid,
                                            data={"compact": False}))["tasks"]}
    assert set(tasks) == {prereq, replacement, downstream}
    assert tasks[replacement]["predecessors"] == [prereq]
    assert tasks[downstream]["predecessors"] == [replacement]
    assert tasks[replacement]["status"] == "todo"
    notes = (await call(client, h, "list_notes", project_id=pid))["notes"]
    assert len(notes) == 3
    assert set(changed["last_review"]["note_ids"]) == {n["id"] for n in notes}
    for note in notes:
        await call(client, h, "delete_note", item_id=note["id"])
    dashboard = await client.get(f"/api/pms/projects/{pid}/dashboard?include_context=true", headers=auth)
    history = dashboard.json()["plan_history"]["entries"]
    assert history[0]["retired_titles"] == ["old A", "old B"]
    assert history[0]["reason"] == "common cause"
    assert history[0]["rewired_count"] == 2
    assert history[0]["revision"] == changed["revision"]
    assert history[1]["retired_ids"] == []


    await call(client, h, "update_task", item_id=replacement, data={"title": "changed strategy"})
    latest = await call(client, h, "plan_snapshot", project_id=pid)
    assert latest["health"] == "changed" and latest["plan_revision"] != changed["plan_revision"]
    dashboard = await client.get(f"/api/pms/projects/{pid}/dashboard?include_context=true", headers=auth)
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()["plan"]["health"] == "changed"


async def test_adaptive_plan_rejects_cycles_and_preserves_done_work(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "cyclic"}))["id"]

    async def add(title, **fields):
        return (await call(client, h, "create_task", project_id=pid,
                           data={"title": title, **fields}))["task"]["id"]

    old = await add("old")
    middle = await add("middle", predecessors=[old])
    replacement = await add("replacement", predecessors=[middle])
    done = await add("done", status="done")
    snapshot = await call(client, h, "plan_snapshot", project_id=pid)
    for retire in ([old], [done]):
        response = await client.post("/api/agent/pms", headers=h, json={
            "operation": "revise_plan", "project_id": pid,
            "data": {"revision": snapshot["revision"], "reason": "replace",
                     "retire_ids": retire, "replacement_id": replacement}})
        assert response.status_code == 422, response.text
    assert (await call(client, h, "plan_snapshot", project_id=pid)) == snapshot
    assert not (await call(client, h, "list_notes", project_id=pid))["notes"]
    assert len((await call(client, h, "list_tasks", project_id=pid))["tasks"]) == 4


async def test_project_memory_shared_reports_and_source_revision_signals(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    other = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "memory"}))["id"]
    source = "owner/repo@refs/heads/main"
    first = {"kind": "source_revision", "text": "reviewed plan", "source": source,
             "commit": "a" * 40, "reviewed": True}
    entries = [{"kind": "finding", "text": "shared cause", "evidence": "src/a.py"},
               {"kind": "hypothesis", "text": "possible race"}, first]
    result = await call(client, h, "record_context", project_id=pid, data={"entries": entries})
    assert result["recorded"] == 3
    page = await call(client, other, "get_context", project_id=pid, data={"limit": 2})
    assert [e["kind"] for e in page["entries"]] == ["source_revision", "hypothesis"]
    assert page["next_offset"] == 2
    assert page["sources"][0]["health"] == "matches"
    await call(client, other, "record_context", project_id=pid, data={"entries": [
        {**first, "commit": "b" * 40, "reviewed": False},
        {**first, "source": "owner/repo@refs/heads/feature", "commit": "c" * 40, "reviewed": False}]})
    page = await call(client, h, "get_context", project_id=pid)
    signals = {s["source"]: s for s in page["sources"]}
    assert signals[source]["health"] == "revision_changed"
    assert signals["owner/repo@refs/heads/feature"]["health"] == "unreviewed"
    await call(client, h, "record_context", project_id=pid,
               data={"entries": [{**first, "commit": "b" * 40}]})
    await call(client, h, "create_task", project_id=pid, data={"title": "new approach"})
    page = await call(client, h, "get_context", project_id=pid)
    assert next(s for s in page["sources"] if s["source"] == source)["health"] == "plan_changed"
    response = await client.post("/api/agent/pms", headers=h, json={
        "operation": "record_context", "project_id": pid,
        "data": {"entries": [first, {"kind": "source_revision", "text": "missing SHA"}]}})
    assert response.status_code == 422
    assert (await call(client, h, "get_context", project_id=pid))["total"] == 6
    dashboard = await client.get(f"/api/pms/projects/{pid}/dashboard?include_context=true", headers=auth)
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()["memory"]["total"] == 6


async def test_replay_shared_sdk_cause_legacy_vs_adaptive(client, auth, make_dir):
    """Same final plan and preserved intent; compare management calls, not model performance."""
    h = await agent(client, auth, make_dir)

    async def setup(name):
        pid = (await call(client, h, "create_project", data={"name": name}))["id"]
        ids = {}
        for title, deps in [("source map", []), ("SDK gap A", ["source map"]),
                            ("SDK gap B", ["SDK gap A"]), ("shared serialization", []),
                            ("independent UI", []), ("integration", ["SDK gap B", "independent UI"]),
                            ("deployment", ["integration"])]:
            item = await call(client, h, "create_task", project_id=pid,
                              data={"title": title, "predecessors": [ids[d] for d in deps]})
            ids[title] = item["task"]["id"]
        return pid, ids

    async def final_plan(pid):
        tasks = (await call(client, h, "list_tasks", project_id=pid, data={"compact": False}))["tasks"]
        by_id = {t["id"]: t["title"] for t in tasks}
        return {t["title"]: (t["status"], sorted(by_id[p] for p in t["predecessors"])) for t in tasks}

    legacy_pid, old = await setup("legacy replay")
    adaptive_pid, new = await setup("adaptive replay")
    counts = {"legacy": 0, "adaptive": 0}

    async def action(arm, op, **kwargs):
        counts[arm] += 1
        return await call(client, h, op, **kwargs)

    # Legacy API: explicitly carry the common prerequisite, move downstream
    # references, document each superseded task, then delete it in safe order.
    await action("legacy", "update_task", item_id=old["shared serialization"],
                 data={"predecessors": [old["source map"]]})
    await action("legacy", "update_task", item_id=old["integration"],
                 data={"predecessors": [old["shared serialization"], old["independent UI"]]})
    for title in ["SDK gap B", "SDK gap A"]:
        await action("legacy", "create_note", project_id=legacy_pid, data={
            "title": "Superseded: " + title,
            "body": f"{old[title]} replaced by {old['shared serialization']} after common cause discovery"})
        await action("legacy", "delete_task", item_id=old[title])

    snap = await action("adaptive", "plan_snapshot", project_id=adaptive_pid)
    await action("adaptive", "revise_plan", project_id=adaptive_pid, data={
        "revision": snap["revision"], "reason": "Common SDK serialization cause",
        "evidence": "source map and shared serialization path",
        "retire_ids": [new["SDK gap A"], new["SDK gap B"]],
        "replacement_id": new["shared serialization"],
    })
    assert await final_plan(legacy_pid) == await final_plan(adaptive_pid)
    assert counts == {"legacy": 6, "adaptive": 2}
    assert all(status != "done" for status, _ in (await final_plan(adaptive_pid)).values())
    assert "deployment" in await final_plan(adaptive_pid)
    notes = (await call(client, h, "list_notes", project_id=adaptive_pid))["notes"]
    assert all(any(new[title] in n["body"] for n in notes) for title in ["SDK gap A", "SDK gap B"])


async def test_task_receipt_is_built_once_before_commit(client, auth, make_dir, monkeypatch):
    import asyncio

    from sqlalchemy.ext.asyncio import AsyncSession

    from ttakkari.pms import service as svc

    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "receipt order"}))["id"]
    parent = (await call(client, h, "create_task", project_id=pid, data={"title": "parent"}))["task"]
    child = (await call(client, h, "create_task", project_id=pid,
                        data={"title": "child", "parent_id": parent["id"]}))["task"]
    events = []
    real_commit = AsyncSession.commit
    real_tree = svc.tree
    real_summary = svc.write_summary

    async def commit(db):
        events.append((asyncio.current_task(), "commit"))
        await real_commit(db)

    async def tree(db, project_id):
        if str(project_id) == pid:
            events.append((asyncio.current_task(), "tree"))
        return await real_tree(db, project_id)

    def summary(*args, **kwargs):
        events.append((asyncio.current_task(), "summary"))
        return real_summary(*args, **kwargs)

    def request_events():
        # Lifespan consumers can commit from separate tasks during the request.
        request_task = next(task for task, event in events if event == "tree")
        return [event for task, event in events if task is request_task]

    monkeypatch.setattr(AsyncSession, "commit", commit)
    monkeypatch.setattr(svc, "tree", tree)
    monkeypatch.setattr(svc, "write_summary", summary)
    updated = await call(client, h, "update_task", item_id=child["id"], data={"progress": 60})
    assert request_events() == ["tree", "summary", "commit"]
    assert updated["task"]["progress"] == 60
    assert updated["ancestors"][0]["id"] == parent["id"]
    assert "tasks" not in updated

    events.clear()
    deleted = await call(client, h, "delete_task", item_id=child["id"],
                         data={"retirement_reason": "Superseded partial implementation"})
    assert request_events() == ["tree", "summary", "commit"]
    assert deleted["removed"] == 1 and deleted["deleted_id"] == child["id"]
    assert deleted["ancestors"][0]["id"] == parent["id"]
    assert deleted["ancestors"][0]["status"] == "todo"
    assert deleted["ancestors"][0]["progress"] == 0
    assert deleted["project"]["counts"]["done"] == 0


async def test_concurrent_adaptive_writes_only_one_revision_wins(client, auth, make_dir):
    import asyncio

    first = await agent(client, auth, make_dir)
    second = await agent(client, auth, make_dir)
    pid = (await call(client, first, "create_project", data={"name": "concurrent replan"}))["id"]

    async def task(title):
        return (await call(client, first, "create_task", project_id=pid, data={"title": title}))["task"]["id"]

    a, b, replacement = [await task(title) for title in ("old a", "old b", "shared implementation")]
    rev = (await call(client, first, "plan_snapshot", project_id=pid))["revision"]

    async def revise(headers, ident):
        return await client.post("/api/agent/pms", headers=headers, json={
            "operation": "revise_plan", "project_id": pid, "data": {
                "revision": rev, "reason": "Replace overlapping work", "retire_ids": [ident],
                "replacement_id": replacement,
            }})

    results = await asyncio.wait_for(asyncio.gather(revise(first, a), revise(second, b)), timeout=15)
    assert sorted(r.status_code for r in results) == [200, 409]
    current = await call(client, first, "plan_snapshot", project_id=pid)
    assert current["task_total"] == 2
    tasks = (await call(client, first, "list_tasks", project_id=pid))["tasks"]
    assert replacement in {t["id"] for t in tasks}
    assert len({a, b} & {t["id"] for t in tasks}) == 1
    history = (await client.get(f"/api/pms/projects/{pid}/dashboard?include_context=true", headers=auth)).json()["plan_history"]
    assert len(history["entries"]) == 1


async def test_source_baseline_survives_project_memory_feed_rotation(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "memory retention"}))["id"]
    source = "owner/repo@refs/heads/main"
    await call(client, h, "record_context", project_id=pid, data={"entries": [
        {"kind": "source_revision", "text": "baseline reviewed", "source": source,
         "commit": "a" * 40, "reviewed": True}]})
    for i in range(7):
        await call(client, h, "record_context", project_id=pid, data={"entries": [
            {"kind": "finding", "text": f"finding {i}:{j}"} for j in range(12)]})
    result = await call(client, h, "get_context", project_id=pid)
    assert result["total"] == 85 and result["retained"] == 80
    assert result["history_truncated"] is True
    assert result["source_index_truncated"] is False
    assert result["sources"][0]["health"] == "matches"
    await call(client, h, "record_context", project_id=pid, data={"entries": [
        {"kind": "source_revision", "text": "branch moved", "source": source, "commit": "b" * 40}]})
    result = await call(client, h, "get_context", project_id=pid)
    assert result["sources"][0]["health"] == "revision_changed"
    assert result["sources"][0]["reviewed_commit"] == "a" * 40


async def test_plan_read_combines_dependencies_revision_and_lossless_paging(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "combined plan"}))["id"]

    async def add(title, predecessors=()):
        return (await call(client, h, "create_task", project_id=pid,
                           data={"title": title, "description": "large evidence " * 500,
                                 "predecessors": list(predecessors)}))["task"]["id"]

    first = await add("prerequisite")
    old = await add("old", [first])
    replacement = await add("replacement")
    dependent = await add("integration", [old])
    initial = await _list(client, h, pid, include_plan=True, limit=2)
    rest = await _list(client, h, pid, include_plan=True, limit=2, offset=initial["next_offset"])
    assert rest["revision"] == initial["revision"]
    assert initial["revision"] == (await call(client, h, "plan_snapshot", project_id=pid))["revision"]
    rows = {row["id"]: row for row in initial["tasks"] + rest["tasks"]}
    assert rows[old]["predecessors"] == [first]
    assert rows[dependent]["predecessors"] == [old]
    assert "description" not in rows[old]
    assert "revision" not in await _list(client, h, pid)

    await call(client, h, "update_task", item_id=first, data={"progress": 40})
    response = await client.post("/api/agent/pms", headers=h, json={
        "operation": "revise_plan", "project_id": pid, "data": {
            "revision": initial["revision"], "reason": "shared cause",
            "retire_ids": [old], "replacement_id": replacement}})
    assert response.status_code == 409
    fresh = await _list(client, h, pid, include_plan=True)
    assert fresh["plan_revision"] == initial["plan_revision"]
    assert fresh["revision"] != initial["revision"]
    wrong_field = await client.post("/api/agent/pms", headers=h, json={
        "operation": "revise_plan", "project_id": pid, "data": {
            "revision": fresh["plan_revision"], "reason": "shared cause",
            "retire_ids": [old], "replacement_id": replacement}})
    assert wrong_field.status_code == 409 and wrong_field.json()["code"] == "stale_plan"
    assert "plan_revision only tracks structure" in wrong_field.json()["message"]
    old_wbs = "wbs:" + rows[old]["wbs"]
    replacement_wbs = "wbs:" + rows[replacement]["wbs"]
    revision_data = {"operation": "revise_plan", "project_id": pid}
    for write_rev, refs, expected in (
        (initial["revision"], [old_wbs], 409),
        (fresh["revision"], [old, old_wbs], 422),
        (fresh["revision"], ["wbs:999"], 422),
    ):
        r = await client.post("/api/agent/pms", headers=h, json={
            **revision_data, "data": {"revision": write_rev, "reason": "shared cause",
                                      "retire_ids": refs, "replacement_id": replacement_wbs}})
        assert r.status_code == expected
    result = await call(client, h, "revise_plan", project_id=pid, data={
        "revision": fresh["revision"], "reason": "shared cause",
        "retire_ids": [old_wbs], "replacement_id": replacement_wbs})
    assert result["task_total"] == 3
    assert result["last_review"]["retired_ids"] == [old]
    assert result["last_review"]["replacement_id"] == replacement
    after = await _list(client, h, pid, include_plan=True)
    assert after["revision"] == result["revision"]
    assert {row["id"]: row["predecessors"] for row in after["tasks"]} == {
        first: [], replacement: [first], dependent: [replacement]}
    for data in ({"include_plan": True, "compact": False}, {"include_plan": True, "max_chars": 500}):
        response = await client.post("/api/agent/pms", headers=h, json={
            "operation": "list_tasks", "project_id": pid, "data": data})
        assert response.status_code == 422


async def test_source_context_bad_fields_return_exact_retry_example(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "source recovery"}))["id"]
    base = {"kind": "source_revision", "text": "observed", "source": "owner/repo@refs/heads/main"}
    for key in ("sha", "revision"):
        response = await client.post("/api/agent/pms", headers=h, json={
            "operation": "record_context", "project_id": pid, "data": {"entries": [{**base, key: "a" * 40}]}})
        assert response.status_code == 422
        payload = response.json()
        assert payload["code"] == "bad_context_entry"
        assert f"entries.0.{key}:" in payload["message"]
        assert '"commit"' in payload["message"]
        assert "a" * 40 not in payload["message"]
    assert (await call(client, h, "get_context", project_id=pid))["total"] == 0
    result = await call(client, h, "record_context", project_id=pid, data={"entries": [{**base, "commit": "a" * 40}]})
    assert result["recorded"] == 1


async def test_context_search_retained_evidence_and_kind_paging(client, auth, make_dir):
    h = await agent(client, auth, make_dir)
    pid = (await call(client, h, "create_project", data={"name": "handoff lookup"}))["id"]
    receipt = await call(client, h, "record_context", project_id=pid, data={"entries": [
        {"kind": "validation", "text": "SDK check", "evidence": "fixture-receipt-123"},
        {"kind": "hypothesis", "text": "scheduler", "evidence": "fixture-receipt-456"},
        {"kind": "validation", "text": "runtime check", "evidence": "fixture-receipt-789"},
        {"kind": "finding", "text": "unrelated", "evidence": "other-file"},
    ]})
    default = await call(client, h, "get_context", project_id=pid)
    assert "matched" not in default and default["total"] == 4
    query = {"q": "FIXTURE-RECEIPT", "kind": "validation", "limit": 1}
    first = await call(client, h, "get_context", project_id=pid, data=query)
    assert first["search_scope"] == "retained_entries" and first["matched"] == 2
    assert first["entries"][0]["evidence"] == "fixture-receipt-789"
    assert first["next_offset"] == 1 and first["total"] == 4
    second = await call(client, h, "get_context", project_id=pid,
                        data={**query, "offset": first["next_offset"]})
    assert second["entries"][0]["evidence"] == "fixture-receipt-123"
    assert second["next_offset"] is None
    exact = await call(client, h, "get_context", project_id=pid, data={"q": receipt["entry_ids"][1]})
    assert exact["matched"] == 1 and exact["entries"][0]["kind"] == "hypothesis"
    missing = await call(client, h, "get_context", project_id=pid, data={"q": "nonexistent"})
    assert missing["matched"] == 0 and missing["entries"] == [] and missing["next_offset"] is None
