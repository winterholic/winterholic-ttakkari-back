"""세션 토큰으로 PMS 전체를 관리한다. 사용자 API의 검증·트리 연산을 재사용한다."""
from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ttakkari.api import pms
from ttakkari.api.agent import _session
from ttakkari.api.deps import Db
from ttakkari.audit import record
from ttakkari.oplog.limits import clamp_chars, fit
from ttakkari.orchestrator.runtime import OrchestratorSession as AgentSession
from ttakkari.pms import PmsOperation, adaptive, memory
from ttakkari.pms import service as svc
from ttakkari.pms.plan_page import fit_plan_page

router = APIRouter(prefix="/api/agent/pms", tags=["agent"])


class PmsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: PmsOperation
    project_id: uuid.UUID | None = None
    item_id: uuid.UUID | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class ProjectQuery(BaseModel):
    scope: pms.Scope = "all"
    status: pms.ProjectStatus | None = None
    q: str | None = Field(default=None, max_length=200)


class NoteQuery(BaseModel):
    status: Literal["open", "resolved", "all"] = "all"
    kind: pms.NoteKind | None = None


class TaskQuery(BaseModel):
    """list_tasks 선택 필터와 페이지. 모두 생략하면 compact 50개."""
    parent_id: uuid.UUID | None = None  # 직계 자식만. 비우면 필터 없음(최상위만은 depth=0)
    depth: int | None = Field(default=None, ge=0, lt=svc.MAX_DEPTH)
    max_depth: int | None = Field(default=None, ge=0, lt=svc.MAX_DEPTH)
    status: pms.TaskStatus | None = None
    q: str | None = Field(default=None, max_length=200)
    compact: bool = True
    include_plan: bool = False  # compact dependency rows + exact whole-project write revision
    limit: int | None = Field(default=None, ge=1, le=svc.COMPACT_LIMIT_MAX)  # 기본 compact 50 / 전체 25
    offset: int = Field(default=0, ge=0)
    max_chars: int | None = Field(default=None, ge=500, le=16000)  # 응답 크기 상한. 기본 6000


class DashboardQuery(BaseModel):
    today: date | None = None


class ContextQuery(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    limit: int = Field(default=6, ge=1, le=20)
    offset: int = Field(default=0, ge=0)
    q: str | None = Field(default=None, min_length=1, max_length=200)
    kind: memory.ContextKind | None = None


class EmptyData(BaseModel):
    pass


class TaskDeleteData(BaseModel):
    retirement_reason: str | None = Field(default=None, min_length=1, max_length=2000)


def _data(model: type[BaseModel], value: dict[str, Any]) -> Any:
    unknown = set(value) - model.model_fields.keys()
    if unknown:
        raise HTTPException(422, {"code": "bad_fields", "message": f"알 수 없는 PMS 필드: {', '.join(sorted(unknown))}"})
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        if model is memory.ContextBatch:
            # HTTPException responses expose code and message; include bounded diagnostics there.
            issues = exc.errors(include_input=False, include_url=False, include_context=False)[:4]
            paths = "; ".join(
                f"{'.'.join(map(str, error['loc']))[:96]}: {error['msg'][:120]}"
                for error in issues
            )
            raise svc.bad(
                f'Invalid context fields: {paths}. '
                'For source_revision use {"kind":"source_revision","text":"what changed",'
                '"source":"owner/repo@refs/heads/main","commit":"<40 or 64 hex Git commit>","reviewed":false}. '
                'If the commit is unavailable, record a finding with text and evidence.',
                "bad_context_entry",
            ) from exc
        raise HTTPException(422, json.loads(exc.json())) from exc


def _fit_page(page: dict[str, Any], max_chars: int | None) -> dict[str, Any]:
    """응답이 상한을 넘으면 뒤쪽 작업을 덜고 next_offset 을 맞춰, 같은 호출로 이어 읽게 한다."""
    limit = clamp_chars(max_chars)
    tasks = page["tasks"]
    sizes = [len(json.dumps(t, ensure_ascii=False)) + 1 for t in tasks]
    base = len(json.dumps({**page, "tasks": [], "truncated": True, "hint": "x" * 120}, ensure_ascii=False))
    kept, used = 0, base
    for size in sizes:
        if kept and used + size > limit:
            break
        kept, used = kept + 1, used + size
    if kept < len(tasks):
        end = page["offset"] + kept
        page = {**page, "tasks": tasks[:kept], "returned": kept, "has_more": True, "next_offset": end,
                "truncated": True,
                "hint": "응답이 상한(max_chars)을 넘어 줄였습니다. next_offset 으로 이어 읽거나 parent_id·q 로 좁히세요."}
    return fit(page, limit)  # 작업 1건이 상한을 넘는 경우(긴 description)는 문자열을 줄인다


def _required(value: uuid.UUID | None, name: str) -> uuid.UUID:
    if value is None:
        raise HTTPException(422, {"code": "missing_id", "message": f"{name}가 필요합니다."})
    return value


@router.post("")
async def manage(body: PmsIn, sid: AgentSession, db: Db, request: Request) -> Any:
    session = await _session(db, sid)
    if session.archived_at is not None:
        raise HTTPException(403, "보관된 세션입니다.")
    op, data = body.operation, body.data

    if op == "list_projects":
        query = _data(ProjectQuery, data)
        return await pms.list_projects(_="agent", db=db, scope=query.scope,
                                       status_=query.status, q=query.q)

    if op == "create_project":
        model = _data(pms.ProjectIn, {"scope": session.pool, **data})
        return await pms.create_project(body=model, _="agent", db=db, request=request)

    # 항목의 실제 프로젝트를 찾아 기존 관계·필드 검증에 사용한다.
    item_id = body.item_id
    if op in ("update_task", "move_task", "delete_task"):
        item_id = _required(item_id, "item_id")
        project_id = (await pms._task(db, item_id)).project_id
    elif op in ("update_milestone", "delete_milestone"):
        item_id = _required(item_id, "item_id")
        project_id = (await pms._milestone(db, item_id)).project_id
    elif op in ("update_note", "delete_note"):
        item_id = _required(item_id, "item_id")
        project_id = (await pms._note(db, item_id)).project_id
    else:
        project_id = _required(body.project_id, "project_id")
    project = await pms._project(db, project_id)
    if op == "get_context":
        query = _data(ContextQuery, data)
        result = await memory.view(db, project, limit=query.limit, offset=query.offset,
                                   q=query.q, kind=query.kind)
        if query.q is not None or query.kind is not None:
            # A targeted handoff lookup must retain exact evidence locators.
            if len(json.dumps(result, ensure_ascii=False)) > 16000:
                raise svc.bad("Context response is too large; narrow q or limit. No evidence was truncated.",
                              "context_page_too_large")
            return result
        return fit(result, 16000)
    if op == "record_context":
        return await memory.append(db, project_id, _data(memory.ContextBatch, data), sid)
    if op == "plan_snapshot":
        _data(EmptyData, data)
        return await adaptive.snapshot(db, project)
    if op == "revise_plan":
        return await adaptive.revise(db, project_id, _data(adaptive.PlanRevisionIn, data), "agent", sid)

    common = {"_": "agent", "db": db}
    if op == "get_project":
        _data(EmptyData, data)
        return await pms.get_project(project_id, **common)
    if op == "dashboard":
        return await pms.project_dashboard(project_id, **common, today=_data(DashboardQuery, data).today)
    if op == "list_tasks":
        query = _data(TaskQuery, data)
        limit = query.limit or (svc.DEFAULT_LIMIT if query.compact else svc.FULL_LIMIT_MAX)
        if not query.compact and limit > svc.FULL_LIMIT_MAX:
            raise HTTPException(422, {"code": "limit_too_large", "message":
                                      f"compact=false 에서는 limit 을 {svc.FULL_LIMIT_MAX} 이하로 쓰세요. parent_id·q 로 좁히거나 offset 으로 나눠 읽으세요."})
        if query.include_plan and (not query.compact or (query.max_chars is not None and query.max_chars < 4000)):
            raise svc.bad("include_plan requires compact=true and max_chars >= 4000 (default 6000).",
                          "bad_plan_page")
        tasks = None
        if query.include_plan:
            # Same short project lock as writers: one coherent revision and task
            # graph. No commit, review record or remote I/O on this read.
            project = await adaptive.lock_project(db, project_id)
            tasks = await svc.load_tasks(db, project_id)
        page = await svc.tasks_page(db, project_id, parent_id=query.parent_id, depth=query.depth, max_depth=query.max_depth,
                                    status_=query.status, q=query.q, compact=query.compact, limit=limit,
                                    offset=query.offset, tasks=tasks, include_predecessors=query.include_plan)
        if tasks is not None:
            plan_rev, write_rev = adaptive.revisions(project, tasks)
            page.update(revision=write_rev, plan_revision=plan_rev)
            bounded = fit_plan_page(page, clamp_chars(query.max_chars))
            if bounded is None:
                raise svc.bad("A complete dependency row exceeds max_chars; increase it (up to 16000).",
                              "plan_page_too_large")
            return bounded
        return _fit_page(page, query.max_chars)
    if op == "list_milestones":
        _data(EmptyData, data)
        return await pms.list_milestones(project_id, **common)
    if op == "list_notes":
        query = _data(NoteQuery, data)
        return await pms.list_notes(project_id, **common, status_=query.status, kind=query.kind)

    # UUID·필드·선행관계·집계 규칙 검증과 실제 변경은 사용자 화면과 동일한 함수가 처리한다.
    actions = {
        "update_project": (pms.patch_project, pms.ProjectPatch, project_id),
        "create_task": (pms.create_task, pms.TaskIn, project_id),
        "update_task": (pms.patch_task, pms.TaskPatch, item_id),
        "move_task": (pms.move_task, pms.MoveIn, item_id),
        "create_milestone": (pms.create_milestone, pms.MilestoneIn, project_id),
        "update_milestone": (pms.patch_milestone, pms.MilestonePatch, item_id),
        "create_note": (pms.create_note, pms.NoteIn, project_id),
        "update_note": (pms.patch_note, pms.NotePatch, item_id),
    }
    deletes = {"delete_project": pms.delete_project, "delete_task": pms.delete_task,
               "delete_milestone": pms.delete_milestone, "delete_note": pms.delete_note}
    if op in actions:
        fn, schema, ident = actions[op]
        model = _data(schema, data)
        record(db, actor="agent", action=f"pms.agent.{op}", target_type="pms_project", target_id=project_id,
               detail={"session_id": str(sid), "item_id": str(item_id) if item_id else None, "fields": list(data)})
        return await fn(ident, body=model, **common)
    delete_data = _data(TaskDeleteData if op == "delete_task" else EmptyData, data)
    if op == "delete_project":
        await pms.delete_project(project_id, **common, request=request)
        return {"deleted": True}
    record(db, actor="agent", action=f"pms.agent.{op}", target_type="pms_project", target_id=project_id,
           detail={"session_id": str(sid), "item_id": str(item_id)})
    if op == "delete_task":
        return await pms.delete_task(item_id, **common, retirement_reason=delete_data.retirement_reason)
    result = await deletes[op](item_id, **common)
    return result if result is not None else {"deleted": True}
