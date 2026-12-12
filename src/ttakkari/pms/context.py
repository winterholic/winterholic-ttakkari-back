"""Owner-facing project context derived from current goal checkpoints and recorded Runs.

No new state, agent invocation, completion rule or inferred task-to-Run mapping.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import String, case, cast, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.models import AppSetting, ChatSession, Run, RunStatus, SessionKind, utcnow

MAX_GOALS = 12
MAX_RUNS = 12
ACTIVE = (RunStatus.queued, RunStatus.running)


async def project_context(db: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    # Filter by the explicit stored binding, never guess by project/session title.
    # Join only canonical session keys. Do not load every full checkpoint,
    # including archived requests and their history, merely to count matches.
    join_key = AppSetting.key == (literal("lead-work:") + cast(ChatSession.id, String))
    state_expr = AppSetting.value["state"]
    matched = (
        select(ChatSession.id.label("sid"), ChatSession.title, ChatSession.archived_at,
               state_expr.label("state"), AppSetting.value["revision"].label("revision"),
               AppSetting.value["original_request"]["run_id"].as_string().label("request_run_id"),
               AppSetting.value["pms_completion_receipt"].label("receipt"), AppSetting.updated_at,
               func.count().over().label("goal_total"))
        .select_from(AppSetting)
        .join(ChatSession, join_key)
        .where(AppSetting.key.startswith("lead-work:"),
               state_expr["pms_project_id"].as_string() == str(project_id),
               ChatSession.kind == SessionKind.orchestrator)
        .order_by(AppSetting.updated_at.desc(), AppSetting.key)
        .limit(MAX_GOALS)
    )
    rows = (await db.execute(matched)).all()
    goal_total = rows[0].goal_total if rows else 0
    goals = []
    for row in rows:
        sid, state, updated_at = row.sid, row.state, row.updated_at
        children = select(ChatSession.id).where(ChatSession.parent_id == sid,
                                                 ChatSession.kind == SessionKind.worker)
        # Active records first; recent terminal records provide context, not a
        # fabricated proof that a requirement has been met.
        active_order = case((Run.status.in_(ACTIVE), 0), else_=1)
        result = (await db.execute(
            select(Run.id, Run.session_id, Run.status, Run.engine, Run.created_at,
                   Run.started_at, Run.finished_at, Run.heartbeat_at, ChatSession.title)
            .join(ChatSession, ChatSession.id == Run.session_id)
            .where((Run.session_id == sid) | Run.session_id.in_(children))
            .order_by(active_order, Run.created_at.desc(), Run.id)
            .limit(MAX_RUNS + 1)
        )).all()
        runs = [{
            "id": str(r.id), "session_id": str(r.session_id), "title": r.title,
            "role": "lead" if r.session_id == sid else "worker",
            "status": r.status, "engine": r.engine,
            "created_at": r.created_at, "started_at": r.started_at,
            "finished_at": r.finished_at, "heartbeat_at": r.heartbeat_at,
        } for r in result[:MAX_RUNS]]
        requirements = [{
            "id": req["id"], "text": req["text"], "status": req["status"],
            "evidence": req.get("evidence") or "",
        } for req in state.get("requirements", [])]
        goals.append({
            "session_id": str(sid), "session_title": row.title,
            "archived": row.archived_at is not None,
            "revision": row.revision or 0, "updated_at": updated_at,
            "goal": state["goal"], "strategy": state["strategy"],
            "status": state["status"], "next_action": state.get("next_action", ""),
            "blocker": state.get("blocker", ""), "replan_reason": state.get("replan_reason", ""),
            "requirements": requirements,
            "decisions": state.get("decisions", []),
            "validation": state.get("validation", []),
            "original_request_run_id": row.request_run_id,
            "pms_completion_receipt": row.receipt,
            "runs": runs, "runs_truncated": len(result) > MAX_RUNS,
        })
    return {"goals": goals, "goal_total": goal_total,
            "goals_truncated": goal_total > MAX_GOALS, "observed_at": utcnow()}
