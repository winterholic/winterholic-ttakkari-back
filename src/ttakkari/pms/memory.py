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
from ttakkari.pms.source_state import merge_source_index, source_signals

MAX_HISTORY = 80
MAX_BATCH = 12
ContextKind = Literal["finding", "hypothesis", "decision", "validation", "source_revision"]


class ContextEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: ContextKind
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


async def _load(db: AsyncSession, pid: uuid.UUID) -> dict:
    row = await db.get(AppSetting, key(pid), populate_existing=True)
    value = dict(row.value) if row else {"entries": [], "total": 0}
    if "source_index" not in value:
        # Legacy storage can recover only observations still in its feed.
        index, truncated = merge_source_index([], value["entries"],
            truncated=value["total"] > len(value["entries"]))
        value["source_index"] = index
        value["source_index_truncated"] = truncated
    return value


async def view(db: AsyncSession, project: PmsProject, *, limit: int = 12, offset: int = 0,
               plan_revision: str | None = None, q: str | None = None,
               kind: ContextKind | None = None) -> dict[str, Any]:
    stored = await _load(db, project.id)
    if plan_revision is None:
        plan_revision = (await adaptive.snapshot(db, project))["plan_revision"]
    entries = stored["entries"]
    needle = (q or "").strip().casefold()
    newest = [entry for entry in reversed(entries)
              if (kind is None or entry["kind"] == kind)
              and (not needle or any(needle in str(entry.get(field) or "").casefold()
                                    for field in ("id", "session_id", "text", "evidence", "source", "commit")))]
    page = newest[offset:offset + limit]
    sources = source_signals(stored["source_index"], plan_revision)
    result = {"entries": page, "retained": len(entries), "total": stored["total"],
              "history_truncated": stored["total"] > len(entries),
              "next_offset": None, "sources": sources[:8], "source_total": len(sources),
              "source_index_truncated": stored["source_index_truncated"]}
    if q is not None or kind is not None:
        result["matched"] = len(newest)
        result["search_scope"] = "retained_entries"
    # Preserve complete entries and usable pagination rather than trimming fields.
    while len(page) > 1 and len(json.dumps(result, ensure_ascii=False)) > 12_000:
        page.pop()
    result["next_offset"] = offset + len(page) if offset + len(page) < len(newest) else None
    return result


async def append(db: AsyncSession, pid: uuid.UUID, batch: ContextBatch, sid: uuid.UUID) -> dict[str, Any]:
    project = await adaptive.lock_project(db, pid)
    stored = await _load(db, pid)
    plan_revision = (await adaptive.snapshot(db, project))["plan_revision"]
    now = utcnow().isoformat()
    added = [{**entry.model_dump(mode="json"), "id": str(uuid.uuid4()), "session_id": str(sid),
              "recorded_at": now, "plan_revision": plan_revision} for entry in batch.entries]
    index, truncated = merge_source_index(stored["source_index"], added,
                                          truncated=stored["source_index_truncated"])
    value = {"entries": (stored["entries"] + added)[-MAX_HISTORY:],
             "total": stored["total"] + len(added),
             "source_index": index, "source_index_truncated": truncated}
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
