"""오케스트레이터·작업 MCP 서버가 부르는 API(ADR 0006). 토큰에 묶인 세션 자신의 작업 세션만 다룬다.

오케스트레이터는 손자 세션까지, 작업 세션은 자신이 띄운 1단계 하위까지만 닿는다."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from ttakkari.api.deps import Db
from ttakkari.api.pms import TaskIn, _task_response
from ttakkari.api.sessions import ACTIVE, queue_run
from ttakkari.audit import record
from ttakkari.config import get_settings
from ttakkari.delivery.provenance import register_change_set
from ttakkari.delivery.worktree import (
    create_session_worktree,
    is_code_change_request,
    should_isolate_worker,
    validate_writable_roots,
)
from ttakkari.model_catalog import ANTIGRAVITY_MODELS, thinking_level
from ttakkari.models import (
    TERMINAL_RUN_STATUSES,
    Artifact,
    ChatSession,
    PmsProject,
    PmsTask,
    Run,
    RunEvent,
    RunOrigin,
    RunStatus,
    SessionKind,
    Workspace,
    utcnow,
)
from ttakkari.orchestrator import work
from ttakkari.orchestrator.runtime import OrchestratorSession
from ttakkari.pms import adaptive
from ttakkari.pms import service as pms_svc
from ttakkari.runs import (
    code_map,
    context_usage,
    ctx_ab,
    events,
    luna_benchmark,
    prompt_quality,
    session_memo,
    task_card,
    worker_routing,
)
from ttakkari.runs import (
    completion as completion_mod,
)
from ttakkari.runs import profiles as profiles_mod
from ttakkari.runs.account_status import account_status
from ttakkari.runs.manager import manager
from ttakkari.runs.task_card import TaskCard
from ttakkari.runs.termination import CancelRequest

router = APIRouter(prefix="/api/orchestrator", tags=["orchestrator"])
RESULT_CHARS = 4000
MAX_ACTIVE_WORKERS = 20


class QwenFitIn(BaseModel):
    """평시 병렬-fit 판정용 선언. 다 채워야 Qwen 후보가 된다(모르면 탈락, fail closed).

    needs_mcp: MCP 도구(위임·조회)가 필요하면 True. Qwen 하네스에는 MCP가 없어
    파일 읽기·편집·테스트 명령만으로 끝나야 False다.
    narrow_scope: 좁고 자기완결적인 작업이면 True.
    verifiable: 정해진 검사·테스트로 결과를 확인할 수 있으면 True.
    """
    needs_mcp: bool | None = None
    narrow_scope: bool | None = None
    verifiable: bool | None = None


class WorkerIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    # 카드(항목 필드)로 보내면 prompt 는 비워도 된다. 카드가 있으면 항상 같은 틀로 조립한 지시문이 prompt 가 된다.
    prompt: str = Field(default="", max_length=100_000)
    card: TaskCard | None = None
    engine: Literal["auto", "claude", "codex", "antigravity", "muse", "qwen-local", "opencode", "copilot"] = "auto"
    model: str | None = Field(default=None, max_length=100)
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    task_type: worker_routing.TaskType | None = None
    strict_engine: bool = False
    qwen_fit: QwenFitIn | None = None
    # 게임 스튜디오 프로젝트에 대한 작업이면 게임 ID 를 준다. 작업 세션은 그 게임 저장소 workspace 에서 돌고 prompt 에 게임·빌드·잠금 결정이 붙는다.
    game_id: uuid.UUID | None = None
    game_build_id: uuid.UUID | None = None
    # 오케스트레이터와 같은 급(peer_models)을 작업 세션에 쓸 때만 필요하다.
    escalation_reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def compose_card(self):
        if self.card is None and not self.prompt.strip():
            raise ValueError("Give either `prompt` or a task card (goal and done_criteria).")
        self.prompt = task_card.compose(self.prompt, self.card)
        return self

    @model_validator(mode="after")
    def antigravity_model_policy(self):
        if self.engine == "antigravity":
            if self.model is not None and self.model not in ANTIGRAVITY_MODELS:
                raise ValueError("Choose an available Antigravity CLI model from account_usage.")
            if self.effort not in (None, "low", "medium", "high"):
                raise ValueError("Antigravity models support low, medium, or high effort only.")
            selected = self.model or get_settings().worker_default_models["antigravity"]["model"]
            if self.effort and self.effort != thinking_level(selected):
                raise ValueError("Antigravity effort must match the selected model's thinking level.")
        elif self.engine == "muse" and self.model is not None:
            if self.model not in get_settings().engine_models.get("muse", []):
                raise ValueError("Choose a documented Muse Code coding model; model access requires separate verification.")
        elif self.engine in {"opencode", "copilot"} and self.model is not None:
            if self.model not in get_settings().engine_models.get(self.engine, []):
                raise ValueError("Choose a configured model for the selected Copilot engine.")
        elif self.engine == "auto" and self.model is not None:
            if self.model not in {m for models in get_settings().engine_models.values() for m in models}:
                raise ValueError("Choose an available worker model from account_usage.")
            if self.model in ANTIGRAVITY_MODELS and self.effort and self.effort != thinking_level(self.model):
                raise ValueError("Antigravity effort must match the selected model's thinking level.")
        return self


class MessageIn(BaseModel):
    prompt: str = Field(default="", max_length=100_000)
    card: TaskCard | None = None  # 후속 지시도 카드로 보낼 수 있다(새 단계의 목표·완료 기준 등)
    # True 면 이 작업 세션의 엔진 대화를 버리고 새로 시작한다(컨텍스트 교체). 지시는 자기 완결적이어야 한다.
    fresh_context: bool = False
    reroute: bool = False
    task_type: worker_routing.TaskType | None = None
    strict_engine: bool | None = None
    escalation_reason: str | None = Field(default=None, max_length=1000)
    verification_outcome: Literal["passed", "failed"] | None = None
    verification_note: str | None = Field(default=None, max_length=2000)
    verifier_worker_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def require_prompt_unless_verification_only(self):
        if not self.prompt.strip() and self.card is None and self.verification_outcome is None:
            raise ValueError("prompt or a task card is required unless recording verification_outcome.")
        return self

    @model_validator(mode="after")
    def compose_card(self):
        self.prompt = task_card.compose(self.prompt, self.card)
        return self


class VerificationIn(BaseModel):
    outcome: Literal["passed", "failed"]
    note: str | None = Field(default=None, max_length=2000)
    verifier_worker_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None


class WorkerOut(BaseModel):
    worker_id: uuid.UUID
    title: str
    engine: str
    model: str | None = None
    effort: str | None = None
    task_type: str | None = None
    strict_engine: bool = False
    routing: dict | None = None
    verification_required: bool = False
    verification_status: str | None = None
    false_completion: bool | None = None
    completion_status: str | None = None  # 완료|부분|막힘, 상태 줄이 없으면 "위반"
    advisory: str | None = None  # 같은 지시를 반복하기 전에 읽을 경고(연속 완료 미달 등)
    activity: str = "idle"  # working|blocked|stalled|queued|done|partial|failed|cancelled|idle (runs/activity.py)
    activity_detail: str | None = None
    status: str
    context: str = ""
    context_usage: dict | None = None
    active_run_id: uuid.UUID | None = None
    waiting_limit: bool = False
    waiting_reason: str | None = None
    last_progress: str | None = None
    is_stuck: bool = False
    last_result: str | None = None
    last_error: str | None = None
    artifacts: list[str] = Field(default_factory=list)
    # 작업 카드의 "먼저 읽을 것"에 큰 파일이 범위 없이 있을 때 지시한 쪽에 알린다(거절하지 않는다).
    read_budget_warnings: list[str] = Field(default_factory=list)


class ScheduleCreateIn(BaseModel):
    action_type: str
    due_at: str
    payload: dict[str, Any] = Field(default_factory=dict)
    description: str | None = None
    max_attempts: int = 3


class DispatchQueuedRunIn(BaseModel):
    run_id: uuid.UUID
    expected_status: Literal["queued"]
    expected_pool: Literal["personal", "work"]
    expected_claim_owner_generation_id: uuid.UUID
    expected_claim_owner_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_claim_owner_epoch: int = Field(ge=0, strict=True)
    idempotency_key: str = Field(min_length=1, max_length=120)


class ReconcileWorkerLeaseIn(BaseModel):
    run_id: uuid.UUID
    expected_status: Literal["running"]
    expected_pool: Literal["personal", "work"]
    expected_claim_owner_generation_id: uuid.UUID
    expected_claim_owner_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_claim_owner_epoch: int = Field(ge=0, strict=True)
    expected_lease_owner_generation_id: uuid.UUID
    expected_lease_owner_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    idempotency_key: str = Field(min_length=1, max_length=120)


async def _orchestrator(db: Db, sid: uuid.UUID) -> ChatSession:
    s = await db.get(ChatSession, sid)
    if s is None or s.kind != SessionKind.orchestrator or s.archived_at is not None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "오케스트레이터 세션이 아닙니다.")
    return s


async def _manager(db: Db, sid: uuid.UUID) -> ChatSession:
    """Worker-management caller: an orchestrator or a worker session (chat/desk excluded).

    Which targets each caller may touch is decided by _owned_worker; whether it may
    spawn at all is decided by _spawner. Archived or missing sessions stay rejected.
    """
    s = await db.get(ChatSession, sid)
    if s is None or s.archived_at is not None or s.kind not in (SessionKind.orchestrator, SessionKind.worker):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "오케스트레이터·작업 세션만 쓸 수 있습니다.")
    return s


async def _spawner(db: Db, sid: uuid.UUID) -> ChatSession:
    """Session allowed to create worker sessions: an orchestrator, or a worker whose own
    parent is an orchestrator (one delegation level below workers, 2026-10-28 사용자 요청)."""
    s = await _manager(db, sid)
    parent_kind = None
    if s.kind == SessionKind.worker:
        parent = await db.get(ChatSession, s.parent_id) if s.parent_id is not None else None
        parent_kind = parent.kind if parent is not None else None
    if not worker_routing.can_spawn(s.kind, parent_kind):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "작업 세션의 위임은 1단계까지만 허용됩니다.")
    return s


@router.post("/work")
async def manage_work(body: work.WorkIn, sid: OrchestratorSession, db: Db) -> dict:
    sess = await _orchestrator(db, sid)
    if body.operation == "get":
        return await work.view(db, sid)
    saved = await work.checkpoint(db, sess, body)
    record(db, actor="agent", action="work.checkpoint", target_type="session", target_id=sid,
           detail={"revision": saved["revision"], "status": saved["state"]["status"]})
    await db.commit()
    return saved


@router.post("/workers/{worker_id}/dispatch")
async def dispatch_queued_worker_run(worker_id: uuid.UUID, body: DispatchQueuedRunIn,
                                     sid: OrchestratorSession, db: Db) -> dict:
    """Resume one existing queued Run under its owner and generation fence.

    The request key is bound to the exact session/run pair; this operation never
    creates a Run, and manager dispatch deduplicates concurrent starts.
    """
    caller = await _manager(db, sid)
    target = await _owned_worker(db, caller, worker_id)
    expected_key = f"dispatch:{worker_id}:{body.run_id}"
    if body.idempotency_key != expected_key:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "idempotency_key가 대상 Run과 일치하지 않습니다.")
    if target.pool != body.expected_pool or caller.pool != target.pool:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대상 pool을 찾을 수 없습니다.")
    from ttakkari import generation
    from ttakkari.models import RuntimeControl, RuntimeGeneration

    control = await db.get(RuntimeControl, 1)
    owner_id = generation.claim_owner(control) if control else None
    owner = await db.get(RuntimeGeneration, owner_id) if owner_id else None
    runtime = manager.runtime
    if (owner_id != body.expected_claim_owner_generation_id or control.epoch != body.expected_claim_owner_epoch
            or owner is None
            or owner.revision != body.expected_claim_owner_revision or owner.state != "active"
            or runtime is None or runtime.id != owner_id or getattr(runtime, "draining", False) or manager.remote):
        raise HTTPException(status.HTTP_409_CONFLICT, "claim owner 또는 active generation이 바뀌었습니다.")

    run = await db.scalar(select(Run).where(Run.id == body.run_id, Run.session_id == target.id)
                           .execution_options(populate_existing=True))
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대상 Run이 없습니다.")
    if run.status == RunStatus.queued:
        started = await manager.dispatch(
            target.id, expected_run_id=body.run_id, expected_pool=body.expected_pool,
            expected_claim_owner_generation_id=body.expected_claim_owner_generation_id,
            expected_claim_owner_revision=body.expected_claim_owner_revision,
            expected_claim_owner_epoch=body.expected_claim_owner_epoch,
        )
        await db.refresh(run)
        if run.status == RunStatus.queued and started is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "현재 세션 대기열·claim fence에서 dispatch되지 않았습니다.")
    elif run.status not in (RunStatus.running, RunStatus.succeeded, RunStatus.failed,
                             RunStatus.cancelled, RunStatus.interrupted):
        raise HTTPException(status.HTTP_409_CONFLICT, "Run 상태가 expected_status와 다릅니다.")
    return {"session_id": str(target.id), "run_id": str(run.id), "pool": target.pool,
            "status": run.status, "idempotent": True}


@router.post("/workers/{worker_id}/reconcile")
async def reconcile_worker_lease(worker_id: uuid.UUID, body: ReconcileWorkerLeaseIn,
                                 sid: OrchestratorSession, db: Db) -> dict:
    """Fenced reconciliation of one owned worker's recorded orphan lease."""
    caller = await _manager(db, sid)
    target = await _owned_worker(db, caller, worker_id)
    expected_key = f"reconcile:{worker_id}:{body.run_id}:{body.expected_lease_owner_generation_id}"
    if body.idempotency_key != expected_key:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "idempotency_key가 대상 lease와 일치하지 않습니다.")
    if target.pool != body.expected_pool or caller.pool != target.pool:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대상 pool을 찾을 수 없습니다.")
    from ttakkari import generation
    from ttakkari.models import RuntimeControl, RuntimeGeneration

    control = await db.get(RuntimeControl, 1)
    current_id = generation.claim_owner(control) if control else None
    current = await db.get(RuntimeGeneration, current_id) if current_id else None
    runtime = manager.runtime
    if (current_id != body.expected_claim_owner_generation_id or control.epoch != body.expected_claim_owner_epoch
            or current is None
            or current.revision != body.expected_claim_owner_revision or current.state != "active"
            or runtime is None or runtime.id != current_id or getattr(runtime, "draining", False) or manager.remote):
        raise HTTPException(status.HTTP_409_CONFLICT, "현재 active claim owner가 바뀌었습니다.")
    run = await db.scalar(select(Run).where(Run.id == body.run_id, Run.session_id == target.id)
                           .execution_options(populate_existing=True))
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대상 Run이 없습니다.")
    if run.status != body.expected_status:
        raise HTTPException(status.HTTP_409_CONFLICT, "Run 상태가 expected_status와 다릅니다.")
    from ttakkari import executor_reconcile

    result = await executor_reconcile.reconcile_one(
        body.run_id, expected_owner_generation_id=body.expected_lease_owner_generation_id,
        expected_owner_revision=body.expected_lease_owner_revision,
        expected_run_status=body.expected_status,
        expected_claim_owner_generation_id=body.expected_claim_owner_generation_id,
        expected_claim_owner_revision=body.expected_claim_owner_revision,
        expected_claim_owner_epoch=body.expected_claim_owner_epoch,
    )
    return {"session_id": str(target.id), "pool": target.pool, **result}


async def _owned_worker(db: Db, caller: ChatSession, worker_id: uuid.UUID) -> ChatSession:
    """Target of a worker-management call: a direct child of the caller, or (for
    orchestrator callers) a grandchild. Cross-tree targets stay 404 without a hint."""
    w = await db.get(ChatSession, worker_id)
    grandparent_id = None
    if w is not None and w.parent_id is not None and w.parent_id != caller.id:
        parent = await db.get(ChatSession, w.parent_id)
        grandparent_id = parent.parent_id if parent is not None else None
    if w is None or not worker_routing.owns_worker_target(caller.id, caller.kind, w.parent_id, grandparent_id):
        if caller.kind == SessionKind.orchestrator:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "이 오케스트레이터의 작업 세션이 아닙니다.")
        raise HTTPException(status.HTTP_404_NOT_FOUND, "이 작업 세션의 하위 세션이 아닙니다.")
    return w


async def _out(db: Db, w: ChatSession, detail: bool = False) -> WorkerOut:
    # 다른 태스크(매니저)가 방금 바꾼 상태를 읽어야 해서 identity map 의 낡은 값을 덮어쓴다.
    runs = list(await db.scalars(select(Run).where(Run.session_id == w.id).order_by(Run.created_at.desc()).limit(5)
                                 .execution_options(populate_existing=True)))
    active = next((r for r in runs if r.status in ACTIVE), None)
    done = next((r for r in runs if r.status not in ACTIVE), None)
    ctx = await context_usage.latest(db, w)
    out = WorkerOut(worker_id=w.id, title=w.title, engine=w.engine, model=w.model, effort=w.effort,
                    task_type=w.worker_task_type, strict_engine=w.strict_engine,
                    status=active.status if active else (done.status if done else "idle"),
                    active_run_id=active.id if active else None,
                    context=context_usage.describe(ctx), context_usage=ctx)
    if active:
        from ttakkari.api.desk_feedback import progress_label, quota_wait_reason
        if active.status == RunStatus.queued:
            latest_event = await db.scalar(select(RunEvent).where(RunEvent.run_id == active.id)
                                           .order_by(RunEvent.seq.desc()).limit(1))
            out.waiting_reason = quota_wait_reason(active, latest_event)
            out.waiting_limit = out.waiting_reason is not None
        elif active.status == RunStatus.running:
            from ttakkari.runs.manager import manager
            out.is_stuck = bool(active.pid is None and active.id not in manager._handles)

        prog_ev = await db.scalar(select(RunEvent).where(
            RunEvent.run_id == active.id,
            RunEvent.type.in_(("tool.result", "tool.call", "message", "run.diff", "checkpoint"))
        ).order_by(RunEvent.seq.desc()).limit(1))
        out.last_progress = progress_label(prog_ev)
    if runs:
        out.routing = await db.scalar(select(RunEvent.payload).where(
            RunEvent.run_id == runs[0].id, RunEvent.type == "worker.routing").order_by(RunEvent.seq.desc()).limit(1))
    usage_info = (done.usage or {}) if done is not None else {}
    out.verification_required = bool(
        usage_info.get("verification_required")
        or (out.routing or {}).get("verification_required")
        or worker_routing.needs_independent_verification(w.worker_task_type, (done.model if done else None) or w.model)
    )
    out.verification_status = usage_info.get("verification_status") or (
        "pending" if out.verification_required else None
    )
    out.false_completion = usage_info.get("false_completion")
    if comp := usage_info.get("completion"):
        out.completion_status = "위반" if comp.get("violation") else comp.get("status")
    if impact_warnings := usage_info.get("impact_check_warnings"):
        out.read_budget_warnings = [*out.read_budget_warnings, *impact_warnings]
    streak = 0
    for r in runs:  # 최신순. 진행 중이거나 계약 대상이 아닌 Run 에서 끊는다.
        c = (r.usage or {}).get("completion") if r.status not in ACTIVE else None
        if not c or (not c.get("violation") and c.get("status") == "완료"):
            break
        streak += 1
    if streak >= 2:
        newest = ((runs[0].usage or {}).get("completion") or {}).get("remaining")
        out.advisory = (f"최근 {streak}회 연속 완료 기준 미달(부분·막힘·상태 줄 없음)이다. 같은 지시를 또 보내지 말고 "
                        + completion_mod.REMAINING_ADVICE.get(
                            newest, "미충족 항목을 좁힌 단위로 나누거나 다른 엔진·fresh_context로 재계획하라."))
    if done is not None:
        limit = RESULT_CHARS if detail else 300
        out.last_result = (done.result_text or "")[:limit] or None
        out.last_error = (done.error or "")[:limit] or None
        if detail:
            arts = await db.scalars(select(Artifact.filename).where(Artifact.run_id == done.id, Artifact.deleted_at.is_(None)))
            out.artifacts = list(arts)
    from ttakkari.runs import activity
    age = (utcnow() - prog_ev.created_at).total_seconds() if active and prog_ev is not None else None
    if active is not None and active.status == RunStatus.running and age is None and active.started_at is not None:
        age = (utcnow() - active.started_at).total_seconds()
    out.activity, out.activity_detail = activity.classify(
        active_status=active.status if active else None, waiting_limit=out.waiting_limit,
        waiting_reason=out.waiting_reason, is_stuck=out.is_stuck,
        last_progress_type=prog_ev.type if active and prog_ev is not None else None, last_progress_age_s=age,
        done_status=done.status if done is not None else None,
        completion_status=(usage_info.get("completion") or {}).get("status"),
        stall_seconds=get_settings().worker_stall_seconds)
    return out


async def _record_verification(
    db: Db, w: ChatSession, outcome: Literal["passed", "failed"],
    note: str | None = None, verifier_worker_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
) -> Run:
    if run_id is not None:
        target = await db.get(Run, run_id)
        if target is None or target.session_id != w.id or target.status in ACTIVE:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "대상 완료 Run을 찾을 수 없습니다.")
    else:
        target = await db.scalar(
            select(Run).where(Run.session_id == w.id, Run.status.not_in(ACTIVE))
            .order_by(Run.created_at.desc()).limit(1)
        )
        if target is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "검증 결과를 기록할 완료된 Run이 없습니다.")
    usage_data = dict(target.usage or {})
    selected_model = usage_data.get("selected_model") or target.model or w.model
    task_type = usage_data.get("task_type") or w.worker_task_type or worker_routing.infer_task_type(selected_model)
    usage_data.update({
        "task_type": task_type,
        "selected_engine": usage_data.get("selected_engine") or target.engine or w.engine,
        "selected_model": selected_model,
        "verification_required": usage_data.get(
            "verification_required",
            worker_routing.needs_independent_verification(task_type, selected_model),
        ),
        "verification_status": outcome,
        "false_completion": outcome == "failed",
        "verification_note": (note or "")[:2000] or None,
        "verifier_worker_id": str(verifier_worker_id) if verifier_worker_id else None,
    })
    target.usage = usage_data
    events.append(db, target, "worker.verification", {
        "worker_id": str(w.id),
        "run_id": str(target.id),
        "task_type": task_type,
        "engine": usage_data["selected_engine"],
        "model": selected_model,
        "outcome": outcome,
        "false_completion": outcome == "failed",
        "note": usage_data["verification_note"],
        "verifier_worker_id": usage_data["verifier_worker_id"],
    })
    record(db, actor="agent", action="orchestrator.verify_worker", target_type="run", target_id=target.id,
           detail={"worker_id": str(w.id), "outcome": outcome, "false_completion": outcome == "failed",
                   "model": selected_model, "task_type": task_type})
    return target


async def _game_worker_context(db: Db, spawner: ChatSession, body: WorkerIn, task_type: str):
    """게임 작업이면 worker 를 게임 저장소 workspace 에서 돌리고 prompt 에 게임·빌드·잠금 결정을 붙인다(TASK-G08). 별도 큐는 없다."""
    from ttakkari.games import worker as game_worker
    from ttakkari.games.contract import GameContractError
    from ttakkari.models import GameProject
    game = await db.get(GameProject, body.game_id)
    if game is None or game.archived_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "게임 프로젝트를 찾을 수 없습니다.")
    try:
        ctx = await game_worker.load_context(db, game, body.game_build_id)
    except GameContractError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND if e.code in {"no_build", "no_workspace"} else status.HTTP_422_UNPROCESSABLE_ENTITY, str(e)) from e
    kind = "verify" if task_type == "verification" else "modify"

    def tag(run: Run) -> None:
        run.usage = {**(run.usage or {}), game_worker.USAGE_KEY: game_worker.run_tag(ctx, kind)}
    return ctx.workspace.id, game_worker.compose_prompt(ctx, kind, body.prompt, studio=await game_worker.prepare_studio(ctx)), tag


def _require_readable_prompt(prompt: str) -> None:
    """띄어쓰기 없는 압축 지시는 받지 않고 다시 쓰게 한다."""
    if not get_settings().worker_prompt_quality_gate:
        return
    if guide := prompt_quality.rewrite_request(prompt):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, {"code": "prompt_compressed", "message": guide})


@router.post("/workers", response_model=WorkerOut, status_code=201)
async def spawn_worker(body: WorkerIn, sid: OrchestratorSession, db: Db) -> WorkerOut:
    _require_readable_prompt(body.prompt)
    spawner = await _spawner(db, sid)
    cap = MAX_ACTIVE_WORKERS if spawner.kind == SessionKind.orchestrator else worker_routing.WORKER_SPAWN_MAX_ACTIVE
    active = await db.scalar(
        select(func.count(func.distinct(ChatSession.id))).join(Run, Run.session_id == ChatSession.id)
        .where(ChatSession.parent_id == spawner.id, Run.status.in_(ACTIVE)))
    if (active or 0) >= cap:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, f"동시에 돌 수 있는 작업 세션은 {cap}개입니다.")
    s = get_settings()
    default = s.worker_default_models.get(body.engine) or {}
    task_type = body.task_type or worker_routing.infer_task_type(body.model)
    if body.engine == "auto" and body.model and not worker_routing.accepts_model(task_type, body.model):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Model is outside the task_type policy; choose an explicit engine to pin it.")
    model = body.model or (worker_routing.ROUTES[task_type][0][0][1] if body.engine == "auto" else default.get("model"))
    engine = body.engine
    model_engine = profiles_mod.model_engine(model)
    effective_engine = engine if engine in {"opencode", "copilot"} else (model_engine or engine)
    effort = worker_routing.effort(
        profiles_mod.Profile(uuid.uuid4(), "routing", effective_engine, model=model),
        body.effort or default.get("effort"),
    )
    matches_copilot_catalog = engine in {"opencode", "copilot"} and model in s.engine_models.get(engine, [])
    if engine != "auto" and model and not matches_copilot_catalog and profiles_mod.model_engine(model) not in (None, engine):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{model} 은(는) {engine} 엔진 모델이 아닙니다.")
    if engine == "qwen-local" and model != "Qwen3.8-Flash-Next-Q2_K":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "qwen-local은 로컬 Qwen3.8 Q2_K 모델만 지원합니다.")
    if engine == "antigravity" and (model not in s.engine_models.get(engine, []) or
                                    (effort is not None and effort not in {"low", "medium", "high"})):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "account_usage에 표시된 Antigravity 모델과 low/medium/high effort를 선택하세요.")
    peer = task_type == "reasoning" or (model or "").lower() in {m.lower() for m in s.peer_models}
    if body.task_type and task_type != "reasoning" and model in s.peer_models:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Peer models require task_type=reasoning.")
    reason = (body.escalation_reason or "").strip()
    if peer and not reason:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            f"{model} 은(는) 오케스트레이터와 같은 급이라 작업 세션에는 escalation_reason 이 필요합니다. "
                            "중요한 설계 결정·어려운 추론·새로운 발상이 필요한 부분만 맡기고, 아니면 sonnet 이나 gpt-6-luna 를 쓰세요.")
    workspace_id, prompt, on_queued = spawner.workspace_id, body.prompt, None
    if body.game_id is not None:
        workspace_id, prompt, on_queued = await _game_worker_context(db, spawner, body, task_type)
    worker_id = uuid.uuid4()
    w = ChatSession(id=worker_id, workspace_id=workspace_id, title=body.title, engine=engine, model=model,
                    effort=effort, kind=SessionKind.worker, parent_id=spawner.id, pool=spawner.pool,
                    worker_task_type=task_type, strict_engine=body.strict_engine)
    db.add(w)
    await db.flush()
    if s.delivery_pipeline_enabled and body.game_id is None and is_code_change_request(body.title, body.prompt) and task_type != "verification":
        base_ws = await db.get(Workspace, workspace_id)
        if base_ws is not None and should_isolate_worker(is_git=base_ws.is_git, is_write=True):
            worktree_root = s.home / "worktrees"
            try:
                worktree = create_session_worktree(Path(base_ws.root_path), w.id, worktrees_root=worktree_root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, f"격리 worktree를 만들 수 없어 작업을 시작하지 않았습니다: {exc}") from exc
            isolated = Workspace(
                name=f"{base_ws.name} · {w.id}",
                root_path=str(worktree.worktree_path),
                is_git=True,
                default_engine=base_ws.default_engine,
                codex_sandbox=base_ws.codex_sandbox,
                extra_writable_roots=[str(p) for p in validate_writable_roots([], worktree.worktree_path)],
                export_allowed=base_ws.export_allowed,
            )
            db.add(isolated)
            await db.flush()
            w.workspace_id = isolated.id
            await register_change_set(
                db,
                session_id=w.id,
                run_id=None,
                repo_path=str(worktree.repo_path),
                branch_name=worktree.branch_name,
                worktree_path=str(worktree.worktree_path),
                base_sha=worktree.base_sha,
                target_branch="main",
            )
            await db.flush()
    if peer:
        record(db, actor="agent", action="orchestrator.escalate", target_type="session", target_id=w.id,
               detail={"model": model, "effort": effort, "reason": reason[:500]})
    fit = body.qwen_fit
    ab_extra, ab_usage = await _card_ab_extra(db, card=body.card, sess=w)

    def _stash_fit(run) -> None:
        if on_queued is not None:
            on_queued(run)
        if fit is not None:
            run.usage = {**(run.usage or {}), "qwen_fit": fit.model_dump()}
        if ab_usage:
            run.usage = {**(run.usage or {}), **ab_usage}

    await queue_run(db, w, prompt + ab_extra, origin=RunOrigin.orchestrator, on_queued=_stash_fit)
    out = await _out(db, w)
    out.read_budget_warnings = [*out.read_budget_warnings, *await _read_budget_warnings(db, w.workspace_id, body.card)]
    return out


async def _card_ab_extra(db: Db, *, card: TaskCard | None, sess: ChatSession,
                         fresh_reset: bool = False) -> tuple[str, dict]:
    """카드 A/B(코드 맵·세션 메모) 추가 지시와 usage 기록. percent=0이면 ("", {}) 그대로 둔다."""
    if card is None:
        return "", {}
    s = get_settings()
    extra, usage = "", {}
    if (arm := ctx_ab.arm("code_map", str(sess.id), ctx_ab.percent_of(s, "worker_code_map_ab_percent"))) != "off":
        usage["code_map_arm"] = arm
        chars = 0
        if arm == "on":
            ws = await db.get(Workspace, sess.workspace_id) if sess.workspace_id else None
            if ws is not None:
                bases = [Path(ws.root_path)] + ([Path(card.location).expanduser()] if card.location else [])
                if text := code_map.build(code_map.targets_from_card(card, bases), bases,
                                          s.worker_code_map_max_chars, s.home / "cache"):
                    extra += "\n\n" + text
                    chars = len(text)
        usage["code_map_chars"] = chars
    if (arm := ctx_ab.arm("session_memo", str(sess.id),
                          ctx_ab.percent_of(s, "worker_session_memo_ab_percent"))) != "off":
        usage["session_memo_arm"] = arm
        chars = 0
        if arm == "on":
            priors = list(await db.scalars(
                select(Run).where(Run.session_id == sess.id, Run.status.in_(TERMINAL_RUN_STATUSES))
                .order_by(Run.created_at.desc()).limit(session_memo.MAX_RUNS)))
            latest = max((r.started_at or r.created_at for r in priors), default=None)
            if priors and session_memo.first_after_reset(
                    fresh_reset, context_usage.reset_at(sess), latest, True):
                diffs = await db.execute(
                    select(RunEvent.run_id, RunEvent.payload).where(
                        RunEvent.run_id.in_([r.id for r in priors]), RunEvent.type == "run.diff"))
                changed: dict = {}
                for rid, payload in diffs:
                    paths = [f["path"] for f in (payload or {}).get("files", []) if f.get("path")]
                    changed[rid] = paths + (payload or {}).get("new_files", [])
                if text := session_memo.build([session_memo.from_run(r, changed.get(r.id, [])) for r in priors]):
                    extra += "\n\n" + text
                    chars = len(text)
        usage["session_memo_chars"] = chars
    return extra, usage


async def _read_budget_warnings(db: Db, workspace_id: uuid.UUID | None, card: TaskCard | None) -> list[str]:
    if card is None or not card.read_first:
        return []
    ws = await db.get(Workspace, workspace_id) if workspace_id else None
    if ws is None:
        return []
    bases = [Path(ws.root_path)] + ([Path(card.location).expanduser()] if card.location else [])
    return task_card.read_budget_warnings(card, bases)


@router.post("/workers/{worker_id}/messages", response_model=WorkerOut, status_code=202)
async def message_worker(worker_id: uuid.UUID, body: MessageIn, sid: OrchestratorSession, db: Db) -> WorkerOut:
    _require_readable_prompt(body.prompt)
    caller = await _manager(db, sid)
    w = await _owned_worker(db, caller, worker_id)
    if w.archived_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "보관된 작업 세션입니다.")
    if body.task_type and not body.reroute:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Changing task_type requires reroute=True.")
    if body.strict_engine is not None:
        w.strict_engine = body.strict_engine
    if body.verification_outcome is not None:
        await _record_verification(db, w, body.verification_outcome, body.verification_note, body.verifier_worker_id)
    if body.reroute:
        # Never alter the engine policy under a running/queued Run or silently discard its work.
        await db.refresh(w, with_for_update=True)
        if await db.scalar(select(Run.id).where(Run.session_id == w.id, Run.status.in_(ACTIVE)).limit(1)):
            raise HTTPException(status.HTTP_409_CONFLICT, "Finish or cancel the active Run after inspecting its progress before rerouting.")
        task_type = body.task_type or w.worker_task_type or worker_routing.infer_task_type(w.model)
        if task_type == "reasoning" and not (body.escalation_reason or "").strip():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "reasoning requires escalation_reason.")
        # Preserve legacy provider conversations under the model they actually used.
        previous = list(await db.scalars(select(Run).where(Run.session_id == w.id).order_by(Run.created_at.desc())))
        saved = dict(w.engine_sessions or {})
        for account in await profiles_mod.accounts(db):
            old = saved.get(str(account.id))
            last = next((r for r in previous if r.profile == account.name), None)
            old_model = (last.model if last else None) or w.model
            if old_model and profiles_mod.model_engine(old_model) != account.engine:
                # Legacy Run.model retained the requested model even after a native engine fallback.
                counterpart = get_settings().model_counterparts.get(old_model.lower())
                old_model = counterpart if profiles_mod.model_engine(counterpart) == account.engine else None
            if old and old_model:
                saved.setdefault(f"{account.id}:{old_model}", old)
        w.engine_sessions = saved
        w.engine, w.worker_task_type = "auto", task_type
        route_engine, route_model = worker_routing.ROUTES[task_type][0][0]
        w.model = route_model
        w.effort = worker_routing.effort(
            profiles_mod.Profile(uuid.uuid4(), "routing", route_engine, model=route_model), "high",
        )
        record(db, actor="agent", action="orchestrator.reroute", target_type="session", target_id=w.id,
               detail={"task_type": task_type, "reason": (body.escalation_reason or "")[:500]})
    if body.fresh_context:
        await _reset(db, w)
    if body.prompt.strip():
        ab_extra, ab_usage = await _card_ab_extra(db, card=body.card, sess=w, fresh_reset=body.fresh_context)

        def _stash_ab(run) -> None:
            if ab_usage:
                run.usage = {**(run.usage or {}), **ab_usage}

        await queue_run(db, w, body.prompt + ab_extra, origin=RunOrigin.orchestrator, on_queued=_stash_ab)
    else:
        await db.commit()
    out = await _out(db, w)
    out.read_budget_warnings = [*out.read_budget_warnings, *await _read_budget_warnings(db, w.workspace_id, body.card)]
    return out


@router.post("/workers/{worker_id}/verification", response_model=WorkerOut)
async def verify_worker(worker_id: uuid.UUID, body: VerificationIn, sid: OrchestratorSession, db: Db) -> WorkerOut:
    caller = await _manager(db, sid)
    w = await _owned_worker(db, caller, worker_id)
    await _record_verification(db, w, body.outcome, body.note, body.verifier_worker_id, body.run_id)
    await db.commit()
    return await _out(db, w, detail=True)


@router.get("/workers/metrics")
async def worker_metrics(sid: OrchestratorSession, db: Db) -> dict:
    orch = await _orchestrator(db, sid)
    rows = list(await db.execute(
        select(Run, ChatSession.worker_task_type)
        .join(ChatSession, ChatSession.id == Run.session_id)
        .where(ChatSession.kind == SessionKind.worker, ChatSession.pool == orch.pool, Run.status.not_in(ACTIVE))
        .order_by(Run.created_at.desc())
        .limit(500)
    ))
    by_model_task: dict[str, dict] = {}
    for run, sess_task in rows:
        u = run.usage or {}
        model = u.get("selected_model") or run.model or "unknown"
        task = u.get("task_type") or sess_task or "general"
        key = f"{model}:{task}"
        bucket = by_model_task.setdefault(key, {
            "model": model, "engine": u.get("selected_engine") or run.engine, "task_type": task,
            "total_runs": 0, "verification_required_runs": 0,
            "verified_passed_runs": 0, "false_completion_runs": 0, "unverified_runs": 0,
            "contract_runs": 0, "contract_violation_runs": 0, "partial_runs": 0, "blocked_runs": 0,
        })
        bucket["total_runs"] += 1
        # 완료 계약(runs/completion.py): 상태 줄 이행률과 부분·막힘 비율을 같은 표에서 본다.
        if comp := u.get("completion"):
            bucket["contract_runs"] += 1
            if comp.get("violation"):
                bucket["contract_violation_runs"] += 1
            bucket["partial_runs"] += comp.get("status") == "부분"
            bucket["blocked_runs"] += comp.get("status") == "막힘"
        if u.get("verification_required"):
            bucket["verification_required_runs"] += 1
        v_status = u.get("verification_status")
        if v_status == "passed":
            bucket["verified_passed_runs"] += 1
        elif v_status == "failed" or u.get("false_completion") is True:
            bucket["false_completion_runs"] += 1
        elif u.get("verification_required"):
            bucket["unverified_runs"] += 1
    return {"pool": orch.pool, "metrics": list(by_model_task.values())}


async def _reset(db: Db, sess: ChatSession) -> bool:
    """엔진 대화를 새로 시작하게 한다. 실행 중이면 그 Run 이 끝날 때 적용한다(True)."""
    running = await db.scalars(select(Run.id).where(Run.session_id == sess.id, Run.status.in_(ACTIVE)))
    if any([await manager.is_owned(rid) for rid in running]):
        await manager.request_context_reset(sess.id)
        return True
    context_usage.reset_engine_sessions(sess)
    await db.commit()
    return False


@router.get("/context")
async def my_context(sid: OrchestratorSession, db: Db) -> dict:
    orch = await _orchestrator(db, sid)
    ctx = await context_usage.latest(db, orch)
    return {"context": context_usage.describe(ctx), **(ctx or {})}


@router.post("/context/reset")
async def reset_my_context(sid: OrchestratorSession, db: Db) -> dict:
    """메인 오케스트레이터 자신의 대화를 다음 턴부터 새로 시작한다. 지금 턴은 그대로 끝난다."""
    orch = await _orchestrator(db, sid)
    deferred = await _reset(db, orch)
    record(db, actor="agent", action="orchestrator.context_reset", target_type="session", target_id=orch.id)
    await db.commit()
    return {"applies": "after this turn" if deferred else "next turn"}


@router.get("/workers", response_model=list[WorkerOut])
async def list_workers(sid: OrchestratorSession, db: Db) -> list[WorkerOut]:
    caller = await _manager(db, sid)
    rows = await db.scalars(select(ChatSession).where(ChatSession.parent_id == caller.id, ChatSession.archived_at.is_(None))
                            .order_by(ChatSession.created_at))
    return [await _out(db, w) for w in rows]


@router.get("/workers/{worker_id}", response_model=WorkerOut)
async def get_worker(worker_id: uuid.UUID, sid: OrchestratorSession, db: Db) -> WorkerOut:
    caller = await _manager(db, sid)
    return await _out(db, await _owned_worker(db, caller, worker_id), detail=True)


@router.post("/workers/{worker_id}/stop", response_model=WorkerOut)
async def stop_worker(worker_id: uuid.UUID, sid: OrchestratorSession, db: Db) -> WorkerOut:
    caller = await _manager(db, sid)
    w = await _owned_worker(db, caller, worker_id)
    runs = list(await db.scalars(select(Run).where(Run.session_id == w.id, Run.status.in_(ACTIVE))))
    # 대기 중인 것부터 지워야 실행 중인 것이 끝나는 순간 다음 것이 시작되지 않는다.
    running = [r for r in runs if await manager.is_owned(r.id)]
    # 기획이 작업자 하나를 멈추는 요청이다. 사용자 중단이 아니라서 기획 목표는 멈추지 않는다(work.after_run 의 isolate).
    stop = CancelRequest(actor="orchestrator", actor_id=str(sid), source="api.orchestrator_stop_worker",
                         reason=f"기획 세션 {sid} 가 작업자 {w.id} 중지를 요청했습니다.", user_intent=False, scope="worker")
    for run in runs:
        if run not in running:
            await manager.cancel_queued(db, run, stop)
    await db.commit()
    for run in running:
        await manager.cancel(run.id, stop)
    # 종료 기록은 실행 태스크가 한다. 잠깐 기다려 최신 상태를 돌려준다.
    for _ in range(40):
        if not await db.scalar(select(Run.id).where(Run.session_id == w.id, Run.status.in_(ACTIVE)).limit(1)):
            break
        await asyncio.sleep(0.25)
    return await _out(db, w)


class StopAllIn(BaseModel):
    reason: str = Field(default="오케스트레이터 전역 중지", max_length=1000)


@router.post("/stop-all")
async def orchestrator_stop_all(
    sid: OrchestratorSession,
    db: Db,
    body: StopAllIn | None = None,
) -> dict[str, Any]:
    """사용자 지시를 받은 오케스트레이터가 소유 세션과 무관하게 활성 에이전트를 전역 중지한다.

    개인 풀은 개인 풀 전체, 회사 풀은 해당 워크스페이스로 권한이 제한된다.
    """
    from ttakkari.runs.agent_control import stop_all_agents

    orch = await _orchestrator(db, sid)
    reason = body.reason if body else "오케스트레이터 전역 중지"
    return await stop_all_agents(
        db,
        pool=orch.pool,
        workspace_id=orch.workspace_id,
        reason=reason,
        actor_id=str(sid),
        source="api.orchestrator_stop_all",
    )


@router.post("/agents/{session_id}/stop")
async def orchestrator_stop_session(
    session_id: uuid.UUID,
    sid: OrchestratorSession,
    db: Db,
    body: StopAllIn | None = None,
) -> dict[str, Any]:
    """특정 세션(다른 오케스트레이터 소유 워커나 기획 세션 포함)을 소유권 제한 없이 중지한다."""
    from ttakkari.runs.agent_control import stop_all_agents

    orch = await _orchestrator(db, sid)
    target = await db.get(ChatSession, session_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "대상을 찾을 수 없습니다.")
    # 명시 지정 중지는 표시 분류를 넘나든다. 범위 안이면 기존 풀 필터를 유지하고, 밖이면 세션 지정만으로 멈춘다.
    inside = target.pool == orch.pool and (orch.pool != "work" or target.workspace_id == orch.workspace_id)
    reason = body.reason if body else f"세션 {session_id} 중지"
    return await stop_all_agents(
        db,
        pool=orch.pool if inside else "all",
        workspace_id=orch.workspace_id if inside else None,
        session_id=session_id,
        reason=reason,
        actor_id=str(sid),
        source="api.orchestrator_stop_agent",
    )


@router.get("/accounts/usage")
async def accounts_usage(sid: OrchestratorSession, db: Db) -> dict:
    """계정별 배정 판단 정보. 회사 업무 오케스트레이터는 회사 그룹 계정만 본다."""
    orch = await _orchestrator(db, sid)
    return await account_status(db, orch.pool)


@router.post("/copilot/activate")
async def activate_copilot(sid: OrchestratorSession, db: Db) -> dict:
    """Enroll/recheck the owner's existing host CLI login without exposing credentials.

    Personal planners only. Idempotent and serialized across generations. A failed
    probe leaves a visible disabled account; no fabricated authentication evidence.
    """
    from ttakkari import copilot_accounts
    from ttakkari.api.accounts import MAX_ACCOUNTS, _out
    from ttakkari.audit import record
    from ttakkari.models import EngineAccount
    from ttakkari.runs import usage, usage_store

    orch = await _orchestrator(db, sid)
    if orch.pool != "personal":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "호스트 Copilot 개인 계정은 개인 기획 세션에서만 등록할 수 있습니다.")
    await db.execute(select(func.pg_advisory_xact_lock(0x54544B, 72)))
    rows = await profiles_mod.accounts(db)
    account = next((a for a in rows if a.engine == "copilot" and a.config_dir is None), None)
    if account is not None and account.pool != "personal":
        raise HTTPException(status.HTTP_409_CONFLICT, "기존 호스트 Copilot 계정의 범위를 먼저 확인해야 합니다.")
    if account is None:
        if len(rows) >= MAX_ACCOUNTS:
            raise HTTPException(status.HTTP_409_CONFLICT, f"계정은 {MAX_ACCOUNTS}개까지입니다.")
        account = EngineAccount(id=uuid.uuid4(), name="GitHub Copilot CLI", engine="copilot", config_dir=None,
                                pool="personal", enabled=False, work_enabled=False,
                                priority=max((a.priority for a in rows), default=-1)+1,
                                work_priority=max((a.work_priority or 0 for a in rows), default=0)+1,
                                max_used_percent=100)
        db.add(account)
    checked = await asyncio.to_thread(copilot_accounts.check_auth, None, is_system=True)
    account.enabled = checked.get("auth_state") == "authenticated"
    record(db, action="account.copilot_activate", target_type="account", target_id=account.id,
           detail={"enabled": account.enabled, "actor_session": str(sid)})
    await db.commit()
    observation = await usage.usage_for(account.id, "copilot", None, refresh=True)
    await usage_store.record(account.id, observation)
    if account.enabled:
        await manager.release_waiting()
    return {"activated": account.enabled, "account": _out(account).model_dump(mode="json"),
            "usage_error": observation.error, "usage_measured_at": observation.updated_at,
            "next_action": "ready_for_runtime_verification" if account.enabled else "check_login_in_accounts"}


@router.post("/luna-common30-v2", status_code=status.HTTP_202_ACCEPTED)
async def start_luna_benchmark(sid: OrchestratorSession, db: Db) -> dict:
    orch = await _orchestrator(db, sid)
    if orch.pool != "personal":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "개인 계정 벤치는 개인 오케스트레이터에서만 실행할 수 있습니다.")
    try:
        job = await luna_benchmark.start(str(sid), db)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return {"job_id": str(job.id), "status": job.status, "contract": luna_benchmark.contract()}


@router.get("/luna-common30-v2/{job_id}")
async def get_luna_benchmark(job_id: uuid.UUID, sid: OrchestratorSession, db: Db,
                             offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=20)) -> dict:
    await _orchestrator(db, sid)
    job = luna_benchmark.get_job(job_id, str(sid))
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "평가 작업을 찾을 수 없습니다.")
    return job.view(offset, limit)


@router.delete("/luna-common30-v2/{job_id}")
async def cancel_luna_benchmark(job_id: uuid.UUID, sid: OrchestratorSession, db: Db) -> dict:
    await _orchestrator(db, sid)
    job = luna_benchmark.get_job(job_id, str(sid))
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "평가 작업을 찾을 수 없습니다.")
    await luna_benchmark.cancel(job)
    return job.view()


@router.get("/pms/projects")
async def pms_projects(sid: OrchestratorSession, db: Db, q: str | None = None) -> dict:
    """Claude 한도 대기 작업을 WBS 에 기록할 PMS 프로젝트를 찾는다."""
    await _orchestrator(db, sid)
    stmt = select(PmsProject).order_by(PmsProject.updated_at.desc())
    if q:
        stmt = stmt.where(PmsProject.name.ilike(f"%{q.strip()}%"))
    rows = list(await db.scalars(stmt.limit(50)))
    return {"projects": [{"id": p.id, "name": p.name, "status": p.status} for p in rows]}


@router.post("/pms/projects/{pid}/tasks", status_code=201)
async def create_pms_task(pid: uuid.UUID, body: TaskIn, sid: OrchestratorSession, db: Db) -> dict:
    """작업자를 배정하지 않고 Claude 초기화 후 처리할 일을 PMS WBS 에 등록한다."""
    await _orchestrator(db, sid)
    project = await adaptive.lock_project(db, pid)
    tasks = await pms_svc.load_tasks(db, pid)
    if len(tasks) >= pms_svc.MAX_TASKS:
        raise pms_svc.bad(f"작업은 프로젝트당 {pms_svc.MAX_TASKS}개까지예요.", "too_many")
    by_id = {t.id: t for t in tasks}
    parent_id = body.parent_id
    if body.after_id:
        sibling = by_id.get(body.after_id)
        if sibling is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "기준 작업이 없어요.")
        parent_id = sibling.parent_id
    elif parent_id and parent_id not in by_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "상위 작업이 없어요.")
    _, nodes = pms_svc.build(tasks)
    if parent_id and nodes[parent_id].depth + 1 >= pms_svc.MAX_DEPTH:
        raise pms_svc.bad(f"작업은 {pms_svc.MAX_DEPTH}단계까지만 나눌 수 있어요.", "too_deep")
    pms_svc.check_dates(body.start_date, body.end_date)
    task = PmsTask(project_id=pid, parent_id=parent_id, title=body.title.strip(), description=body.description,
                   priority=body.priority, assignee=body.assignee.strip() if body.assignee else None,
                   start_date=body.start_date, end_date=body.end_date, status="todo", progress=0)
    task.id = uuid.uuid4()
    task.predecessors = pms_svc.clean_predecessors(task, body.predecessors, tasks)
    siblings = pms_svc.siblings(tasks, parent_id)
    index = next((i + 1 for i, sibling in enumerate(siblings) if sibling.id == body.after_id), len(siblings))
    db.add(task)
    siblings.insert(index, task)
    pms_svc.resequence(siblings)
    await db.flush()
    result = {"project": {"id": project.id, "name": project.name}, **await _task_response(db, task)}
    await db.commit()
    return result


def _schedule_out(s: Any) -> dict[str, Any]:
    return {
        "id": str(s.id),
        "action_type": s.action_type,
        "payload": s.payload,
        "due_at": s.due_at.isoformat(),
        "status": s.status,
        "owner_id": s.owner_id,
        "leased_until": s.leased_until.isoformat() if s.leased_until else None,
        "attempts": s.attempts,
        "max_attempts": s.max_attempts,
        "description": s.description,
        "last_error": s.last_error,
        "result": s.result,
        "created_at": s.created_at.isoformat(),
        "updated_at": s.updated_at.isoformat(),
        "executed_at": s.executed_at.isoformat() if s.executed_at else None,
    }


@router.post("/schedules", status_code=status.HTTP_201_CREATED)
async def create_schedule_route(body: ScheduleCreateIn, sid: OrchestratorSession, db: Db) -> dict:
    from ttakkari.schedules import create_schedule
    orch = await _orchestrator(db, sid)
    payload = dict(body.payload)
    if body.action_type == "send_message":
        # 호출 기획이 자기 세션에 건 예약만 목표 후속의 소유자가 된다(work.is_self_schedule). 표식은 서버가 찍고 입력은 버린다.
        payload.pop(work.SELF_SCHEDULE_MARK, None)
        if str(payload.get("session_id")) == str(sid):
            payload[work.SELF_SCHEDULE_MARK] = str(sid)
    if body.action_type == "stop_all":
        # 지정 없는 예약 중지는 예약한 오케스트레이터의 풀·워크스페이스를 넘지 못한다. 페이로드로 범위를 넓힐 수 없다.
        # 명시 세션 지정은 표시 분류를 넘나들 수 있어 풀 필터를 떼고 세션 지정만 남긴다.
        payload["scope_pool"] = orch.pool
        payload.pop("workspace_id", None)
        if orch.pool == "work":
            payload["workspace_id"] = str(orch.workspace_id)
        if payload.get("session_id"):
            try:
                target = await db.get(ChatSession, uuid.UUID(str(payload["session_id"])))
            except ValueError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "session_id 형식이 올바르지 않습니다.") from exc
            if target is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "대상 세션을 찾을 수 없습니다.")
            if target.pool != orch.pool or (orch.pool == "work" and target.workspace_id != orch.workspace_id):
                payload["scope_pool"] = "all"
                payload.pop("workspace_id", None)
    try:
        item = await create_schedule(
            db,
            action_type=body.action_type,
            due_at=body.due_at,
            payload=payload,
            description=body.description,
            max_attempts=body.max_attempts,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return _schedule_out(item)


@router.get("/schedules")
async def list_schedules_route(sid: OrchestratorSession, db: Db,
                               status: str | None = None,
                               limit: int = Query(50, ge=1, le=100)) -> dict:
    from ttakkari.schedules import list_schedules
    await _orchestrator(db, sid)
    items = await list_schedules(db, status=status, limit=limit)
    return {"schedules": [_schedule_out(s) for s in items]}


@router.delete("/schedules/{schedule_id}")
async def cancel_schedule_route(schedule_id: uuid.UUID, sid: OrchestratorSession, db: Db) -> dict:
    from ttakkari.schedules import cancel_schedule
    await _orchestrator(db, sid)
    cancelled = await cancel_schedule(db, schedule_id)
    if not cancelled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "예약 작업을 찾을 수 없거나 이미 완료/취소되었습니다.")
    return {"cancelled": True, "id": str(schedule_id)}

