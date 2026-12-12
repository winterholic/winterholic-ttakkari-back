"""Owner-facing project context derived from current goal checkpoints and recorded Runs.

No new state, agent invocation, completion rule or inferred task-to-Run mapping.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.models import AppSetting, ChatSession, Run, RunStatus, SessionKind, utcnow

MAX_GOALS = 12
MAX_RUNS = 12
ACTIVE = (RunStatus.queued, RunStatus.running)


async def project_context(db: AsyncSession, project_id: uuid.UUID) -> dict[str, Any]:
    # Filter by the explicit stored binding, never guess by project/session title.
    rows = (await db.execute(
        select(AppSetting.key, AppSetting.value, AppSetting.updated_at)
        .where(AppSetting.key.startswith("lead-work:"),
               AppSetting.value["state"]["pms_project_id"].as_string() == str(project_id))
        .order_by(AppSetting.updated_at.desc(), AppSetting.key)
    )).all()
    candidates = {}
    for key, value, updated_at in rows:
        try:
            sid = uuid.UUID(key.removeprefix("lead-work:"))
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("state"), dict):
            candidates[sid] = (value, updated_at)

    sessions = {}
    if candidates:
        sessions = {s.id: s for s in await db.scalars(
            select(ChatSession).where(ChatSession.id.in_(candidates),
                                      ChatSession.kind == SessionKind.orchestrator)
        )}
    ids = [sid for sid in candidates if sid in sessions]
    goals = []
    for sid in ids[:MAX_GOALS]:
        session = sessions[sid]
        value, updated_at = candidates[sid]
        state = value["state"]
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
        original = value.get("original_request") or {}
        requirements = [{
            "id": req["id"], "text": req["text"], "status": req["status"],
            "evidence": req.get("evidence") or "",
        } for req in state.get("requirements", [])]
        goals.append({
            "session_id": str(sid), "session_title": session.title,
            "archived": session.archived_at is not None,
            "revision": value.get("revision", 0), "updated_at": updated_at,
            "goal": state["goal"], "strategy": state["strategy"],
            "status": state["status"], "next_action": state.get("next_action", ""),
            "blocker": state.get("blocker", ""), "replan_reason": state.get("replan_reason", ""),
            "requirements": requirements,
            "decisions": state.get("decisions", []),
            "validation": state.get("validation", []),
            "original_request_run_id": original.get("run_id"),
            "pms_completion_receipt": value.get("pms_completion_receipt"),
            "runs": runs, "runs_truncated": len(result) > MAX_RUNS,
        })
    return {"goals": goals, "goal_total": len(ids),
            "goals_truncated": len(ids) > MAX_GOALS, "observed_at": utcnow()}
