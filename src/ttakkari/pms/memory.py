"""Optional project memory: agent-reported findings and source revision observations.

Records are not independent verification. No repository polling, shell execution,
new model call, or execution gate is introduced here.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from ttakkari.audit import record
from ttakkari.models import AppSetting, PmsProject, utcnow
from ttakkari.pms import adaptive

MAX_HISTORY = 80
MAX_BATCH = 12


class ContextEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["finding", "hypothesis", "decision", "validation", "source_revision"]
    text: str = Field(min_length=1, max_length=1200)
    evidence: str = Field(default="", max_length=1200)
    # Explicit stable identity, e.g. owner/repo@refs/heads/main or a component-specific scope.
    source: str | None = Field(default=None, min_length=1, max_length=240)
    commit: str | None = Field(default=None, pattern=r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
    reviewed: bool = False

    @model_validator(mode="after")
    def check_source(self):
        if self.kind == "source_revision":
            if not self.source or not self.commit:
                raise ValueError("source_revision requires source and full commit SHA")
            self.commit = self.commit.lower()
        elif self.source is not None or self.commit is not None or self.reviewed:
            raise ValueError("source fields are only for source_revision")
        return self


class ContextBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[ContextEntry] = Field(min_length=1, max_length=MAX_BATCH)


def key(pid: uuid.UUID) -> str:
    return f"pms-context:{pid}"


def source_signals(entries: list[dict[str, Any]], plan_revision: str) -> list[dict[str, Any]]:
    latest: dict[str, dict] = {}
    reviewed: dict[str, dict] = {}
    for entry in entries:
        if entry["kind"] != "source_revision":
            continue
        source = entry["source"]
        latest[source] = entry
        if entry["reviewed"]:
            reviewed[source] = entry
    result = []
    for source, current in latest.items():
        baseline = reviewed.get(source)
        # A changed SHA is a candidate for review, not proof of a relevant code change.
        if baseline is None:
            health = "unreviewed"
        elif baseline["commit"] != current["commit"]:
            health = "revision_changed"
        elif baseline["plan_revision"] != plan_revision:
            health = "plan_changed"
        else:
            health = "matches"
        result.append({"source": source, "health": health, "commit": current["commit"],
                       "reported_at": current["recorded_at"],
                       "reviewed_commit": baseline["commit"] if baseline else None,
                       "reviewed_at": baseline["recorded_at"] if baseline else None})
    return sorted(result, key=lambda x: (x["reported_at"], x["source"]), reverse=True)


async def _load(db: AsyncSession, pid: uuid.UUID) -> dict:
    row = await db.get(AppSetting, key(pid), populate_existing=True)
    return dict(row.value) if row else {"entries": [], "total": 0}


async def view(db: AsyncSession, project: PmsProject, *, limit: int = 12, offset: int = 0,
               plan_revision: str | None = None) -> dict[str, Any]:
    stored = await _load(db, project.id)
    if plan_revision is None:
        plan_revision = (await adaptive.snapshot(db, project))["plan_revision"]
    entries = stored["entries"]
    newest = list(reversed(entries))
    page = newest[offset:offset + limit]
    sources = source_signals(entries, plan_revision)
    result = {"entries": page, "retained": len(entries), "total": stored["total"],
              "history_truncated": stored["total"] > len(entries),
              "next_offset": None, "sources": sources[:8], "source_total": len(sources)}
    # Preserve complete entries and usable pagination rather than trimming fields.
    while len(page) > 1 and len(json.dumps(result, ensure_ascii=False)) > 12_000:
        page.pop()
    result["next_offset"] = offset + len(page) if offset + len(page) < len(entries) else None
    return result


async def append(db: AsyncSession, pid: uuid.UUID, batch: ContextBatch, sid: uuid.UUID) -> dict[str, Any]:
    project = await adaptive.lock_project(db, pid)
    stored = await _load(db, pid)
    plan_revision = (await adaptive.snapshot(db, project))["plan_revision"]
    now = utcnow().isoformat()
    added = [{**entry.model_dump(mode="json"), "id": str(uuid.uuid4()), "session_id": str(sid),
              "recorded_at": now, "plan_revision": plan_revision} for entry in batch.entries]
    value = {"entries": (stored["entries"] + added)[-MAX_HISTORY:],
             "total": stored["total"] + len(added)}
    row = await db.get(AppSetting, key(pid))
    if row is None:
        db.add(AppSetting(key=key(pid), value=value))
    else:
        row.value = value
    record(db, actor="agent", action="pms.context.append", target_type="pms_project", target_id=pid,
           detail={"session_id": str(sid), "entry_ids": [entry["id"] for entry in added],
                   "kinds": [entry["kind"] for entry in added]})
    await db.commit()
    return {"recorded": len(added), "entry_ids": [entry["id"] for entry in added],
            "retained": len(value["entries"]), "total": value["total"]}
