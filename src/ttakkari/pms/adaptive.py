"""Optional adaptive plan review and atomic leaf consolidation.

Review is a record of agent judgment, not proof of repository freshness.
No timer, model invocation or additional execution gate.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.audit import record
from ttakkari.models import AppSetting, AuditLog, PmsNote, PmsProject, PmsTask, utcnow
from ttakkari.pms import service as svc
from ttakkari.pms.graph_validation import InvalidGraph, validate_graph

TaskRef = uuid.UUID | Annotated[str, Field(max_length=44, pattern=r"^wbs:[1-9][0-9]*(\.[1-9][0-9]*){0,7}$")]


class PlanRevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: str = Field(min_length=64, max_length=64)
    reason: str = Field(min_length=1, max_length=2000)
    evidence: str = Field(default="", max_length=2000)
    retire_ids: list[TaskRef] = Field(default_factory=list, max_length=30)
    replacement_id: TaskRef | None = None


def review_key(pid: uuid.UUID) -> str:
    return f"pms-plan:{pid}"


async def lock_project(db: AsyncSession, pid: uuid.UUID) -> PmsProject:
    project = await db.scalar(select(PmsProject).where(PmsProject.id == pid)
                              .with_for_update().execution_options(populate_existing=True))
    if project is None:
        raise svc.bad("프로젝트가 없어요.", "not_found", 404)
    return project


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), default=str).encode()).hexdigest()


def revisions(project: PmsProject, tasks: list[PmsTask]) -> tuple[str, str]:
    """Structural revision ignores progress/status; write revision includes them."""
    ordered = sorted(tasks, key=lambda t: str(t.id))
    plan = [
        [t.id, t.parent_id, t.position, t.title, t.description, t.priority,
         t.assignee, t.start_date, t.end_date, sorted(map(str, t.predecessors))]
        for t in ordered
    ]
    plan_rev = _digest([project.name, project.description, project.start_date,
                        project.end_date, project.scope, project.members, plan])
    write_rev = _digest([plan_rev, project.status,
                         [[t.id, t.status, t.progress, t.done_at] for t in ordered]])
    return plan_rev, write_rev


async def snapshot(db: AsyncSession, project: PmsProject,
                   tasks: list[PmsTask] | None = None) -> dict[str, Any]:
    tasks = await svc.load_tasks(db, project.id) if tasks is None else tasks
    plan_rev, write_rev = revisions(project, tasks)
    row = await db.get(AppSetting, review_key(project.id), populate_existing=True)
    review = row.value if row else None
    health = ("unreviewed" if not review else
              "reviewed" if review.get("plan_revision") == plan_rev else "changed")
    return {"revision": write_rev, "plan_revision": plan_rev,
            "health": health, "last_review": review, "task_total": len(tasks)}


def _note(pid: uuid.UUID, title: str, body: str) -> PmsNote:
    if len(body) > 20_000:
        raise svc.bad("계획 변경 기록이 너무 깁니다. 기존 내용을 별도로 보존한 뒤 범위를 좁혀 주세요.",
                      "bad_revision")
    return PmsNote(id=uuid.uuid4(), project_id=pid, kind="note", severity="low",
                   status="resolved", title=title[:300], body=body, resolved_at=utcnow())


async def revise(db: AsyncSession, pid: uuid.UUID, body: PlanRevisionIn, actor: str,
                 session_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Consolidate unfinished leaves into an existing unfinished leaf in one commit.

    Empty retire_ids records an optional review. A replacement is optional only
    when no surviving task depends on the retired leaves.
    """
    project = await lock_project(db, pid)
    tasks = await svc.load_tasks(db, pid)
    previous = await snapshot(db, project, tasks)
    if previous["revision"] != body.revision:
        if previous["plan_revision"] == body.revision:
            raise svc.bad("Use the exact revision field from the plan read; plan_revision only tracks structure.",
                          "stale_plan", 409)
        raise svc.bad("계획 또는 진척이 변경됐어요. list_tasks(include_plan=true)로 관련 작업과 revision을 다시 읽어 주세요.",
                      "stale_plan", 409)
    ordered, nodes = svc.build(tasks)
    by_wbs = {f"wbs:{node.wbs}": node.task.id for node in ordered}

    def task_id(ref: TaskRef) -> uuid.UUID:
        if isinstance(ref, uuid.UUID):
            return ref
        if ref not in by_wbs:
            raise svc.bad("The WBS number is absent from the current plan. Copy wbs from the plan read.",
                          "bad_revision")
        return by_wbs[ref]

    retire_ids = [task_id(ref) for ref in body.retire_ids]
    gone = set(retire_ids)
    if len(gone) != len(retire_ids):
        raise svc.bad("중복 작업 ID가 있어요.", "bad_revision")
    if any(i not in nodes or not nodes[i].is_leaf or nodes[i].status == "done" for i in gone):
        raise svc.bad("같은 프로젝트의 미완료 말단만 제외할 수 있어요.", "bad_revision")
    replacement = task_id(body.replacement_id) if body.replacement_id is not None else None
    if replacement is not None and (not gone or replacement in gone or replacement not in nodes
                                    or not nodes[replacement].is_leaf or nodes[replacement].status == "done"):
        raise svc.bad("대체 작업은 제외 대상이 아닌 같은 프로젝트의 미완료 말단이어야 해요.",
                      "bad_revision")
    if gone and project.status == "done":
        raise svc.bad("완료된 프로젝트는 먼저 다시 열어 주세요.", "bad_revision")

    remaining = [t for t in tasks if t.id not in gone]
    gone_str = {str(i) for i in gone}
    # Preserve the original task and dependency context, even when rewiring.
    notes: list[PmsNote] = []
    originals: list[dict[str, Any]] = []
    if gone:
        for ident in retire_ids:
            original = svc.task_out(nodes[ident], svc.today_kst())
            originals.append(original)
            notes.append(_note(pid, "계획 제외: " + nodes[ident].task.title,
                               body.reason + "\n" + body.evidence + "\n" +
                               json.dumps({"task": original, "replacement_id": str(replacement) if replacement else None},
                                          ensure_ascii=False, indent=2)))
    rewired = []
    # Inherit dependencies of retired tasks into the replacement, except retired
    # tasks themselves and the replacement. The final graph is validated below.
    inherited = [str(ref) for ident in retire_ids for ref in nodes[ident].task.predecessors
                 if str(ref) not in gone_str and str(ref) != str(replacement)]
    for task in remaining:
        old = list(map(str, task.predecessors))
        if task.id == replacement:
            proposed = [ref for ref in old if ref not in gone_str] + inherited
        elif gone_str.intersection(old):
            if replacement is None:
                raise svc.bad("남은 선행관계가 있어요. 대체 작업을 지정하거나 먼저 정리하세요.", "bad_revision")
            proposed = [str(replacement) if ref in gone_str else ref for ref in old]
        else:
            continue
        proposed = list(dict.fromkeys(proposed))
        if proposed != old:
            if nodes[task.id].status == "done":
                raise svc.bad("완료된 작업의 선행관계는 변경하지 않아요.", "bad_revision")
            if len(proposed) > 30:
                raise svc.bad("선행 작업은 30개까지예요.", "bad_revision")
            rewired.append({"id": str(task.id), "before": old, "after": proposed})
            task.predecessors = proposed

    try:
        validate_graph({str(task.id): list(map(str, task.predecessors)) for task in remaining})
    except InvalidGraph as exc:
        raise svc.bad("선행관계가 유효하지 않아요: " + str(exc), "bad_predecessor") from exc

    parents = {nodes[i].task.parent_id for i in gone}
    for parent in parents:
        svc.resequence(svc.siblings(remaining, parent))
    # A parent that loses all children must remain unfinished rather than
    # inheriting a misleading completion result from obsolete leaves.
    for parent in parents - {None}:
        if not any(t.parent_id == parent for t in remaining):
            svc.set_status(nodes[parent].task, "todo")
    if rewired:
        notes.append(_note(pid, "재계획: 선행관계 변경", json.dumps(rewired, ensure_ascii=False, indent=2)))
    for note in notes:
        db.add(note)
    for ident in gone:
        await db.delete(nodes[ident].task)
    await db.flush()

    plan_rev, write_rev = revisions(project, remaining)
    review = {"plan_revision": plan_rev, "reason": body.reason, "evidence": body.evidence,
              "reviewed_at": utcnow().isoformat(), "actor": actor,
              "session_id": str(session_id) if session_id else None,
              "previous_plan_revision": previous["plan_revision"],
              "retired_ids": [str(i) for i in retire_ids],
              "replacement_id": str(replacement) if replacement else None,
              "note_ids": [str(n.id) for n in notes]}
    row = await db.get(AppSetting, review_key(pid))
    if row is None:
        db.add(AppSetting(key=review_key(pid), value=review))
    else:
        row.value = review
    record(db, actor=actor, action="pms.plan.revise", target_type="pms_project", target_id=pid,
           detail={**review, "previous_revision": previous["revision"], "revision": write_rev,
                   "retired_tasks": originals, "rewired": rewired})
    await db.commit()
    return {"revision": write_rev, "plan_revision": plan_rev, "health": "reviewed",
            "last_review": review, "task_total": len(remaining)}


async def recent_revisions(db: AsyncSession, pid: uuid.UUID) -> dict[str, Any]:
    """Audit-backed successful adaptive revisions, independent of editable notes."""
    rows = list(await db.scalars(select(AuditLog).where(
        AuditLog.target_type == "pms_project", AuditLog.target_id == str(pid),
        AuditLog.action.in_(("pms.plan.revise", "pms.plan.retire")), AuditLog.outcome == "ok",
    ).order_by(AuditLog.id.desc()).limit(21)))
    entries = []
    for row in rows[:20]:
        detail = row.detail
        entries.append({
            "id": str(row.id), "at": row.at.isoformat(), "actor": row.actor,
            "action": row.action, "reason": detail.get("reason"), "evidence": detail.get("evidence"),
            "revision": detail.get("revision"), "previous_revision": detail.get("previous_revision"),
            "retired_ids": detail.get("retired_ids", []), "replacement_id": detail.get("replacement_id"),
            "retired_titles": [t["title"] for t in detail.get("retired_tasks", [])],
            "rewired_count": len(detail.get("rewired", [])), "note_ids": detail.get("note_ids", []),
        })
    return {"entries": entries, "has_more": len(rows) > 20}
