"""Lossless page bounds for revision-bearing compact plan reads.

Unlike generic text fitting, never remove a predecessor or shorten a task ID.
"""
from __future__ import annotations

import json
from typing import Any


def fit_plan_page(page: dict[str, Any], limit: int) -> dict[str, Any] | None:
    """Keep complete rows, correct continuation metadata and exact revisions."""
    def size(value: dict[str, Any]) -> int:
        return len(json.dumps(value, ensure_ascii=False))

    if size(page) <= limit:
        return page

    def prefix(count: int) -> dict[str, Any]:
        return {**page, "tasks": page["tasks"][:count], "returned": count,
                "has_more": True, "next_offset": page["offset"] + count,
                "truncated": True}

    # A page which cannot retain even one complete row must fail rather than
    # silently omit a dependency or send an endlessly repeating next_offset.
    if not page["tasks"] or size(prefix(1)) > limit:
        return None
    low, high = 1, len(page["tasks"])
    while low < high:
        mid = (low + high + 1) // 2
        if size(prefix(mid)) <= limit:
            low = mid
        else:
            high = mid - 1
    return prefix(low)
