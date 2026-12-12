"""Bounded source review baselines independent of the rolling activity feed."""
from __future__ import annotations

from typing import Any

MAX_SOURCES = 32


def merge_source_index(
    index: list[dict[str, Any]], entries: list[dict[str, Any]], *, truncated: bool = False
) -> tuple[list[dict[str, Any]], bool]:
    """Retain latest observation and review for each recently touched source.

    Order is observation arrival order (not wall clock or JSON object key order).
    A discarded source is never inferred to match.
    """
    by_source = {item["source"]: item for item in index}
    for entry in entries:
        if entry["kind"] != "source_revision":
            continue
        source = entry["source"]
        previous = by_source.pop(source, {})
        observation = {key: entry[key] for key in ("commit", "recorded_at", "plan_revision")}
        by_source[source] = {"source": source, "latest": observation,
                             "reviewed": observation if entry["reviewed"] else previous.get("reviewed")}
        if len(by_source) > MAX_SOURCES:
            del by_source[next(iter(by_source))]
            truncated = True
    return list(by_source.values()), truncated


def source_signals(index: list[dict[str, Any]], plan_revision: str) -> list[dict[str, Any]]:
    result = []
    for item in reversed(index):
        current, baseline = item["latest"], item["reviewed"]
        if baseline is None:
            health = "unreviewed"
        elif baseline["commit"] != current["commit"]:
            health = "revision_changed"
        elif baseline["plan_revision"] != plan_revision:
            health = "plan_changed"
        else:
            health = "matches"
        result.append({"source": item["source"], "health": health, "commit": current["commit"],
                       "reported_at": current["recorded_at"],
                       "reviewed_commit": baseline["commit"] if baseline else None,
                       "reviewed_at": baseline["recorded_at"] if baseline else None})
    return result
