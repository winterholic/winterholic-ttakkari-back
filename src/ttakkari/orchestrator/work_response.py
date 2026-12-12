"""Optional MCP-only projections of successful goal-contract responses.

The persisted state and API are unchanged. Never project errors or silently
truncate requirements, user requests, evidence or server-side state changes.
"""
from __future__ import annotations

import json
from typing import Any

# Internal execution bookkeeping and archived contracts are not needed for an
# ordinary checkpoint. Full get remains available for investigation/handoff.
_INTERNAL = frozenset({
    "history", "progress_ledger", "state_checkpoint_progressed",
    "unchanged_continuations", "transient_retries", "transient_total", "usage_waits",
    "completed_scope", "pending_scope",
})


def project_work_response(raw: str, *, operation: str, response_format: str,
                          submitted_state: dict[str, Any] | None = None) -> str:
    if response_format == "full":
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(data, dict) or "error" in data or "revision" not in data:
        return raw
    state = data.get("state")
    if not isinstance(state, dict):
        return raw
    # Preserve unfamiliar fields by default. In particular, never hide new
    # original/additional user requests or evidence audit results.
    result = {key: value for key, value in data.items() if key not in _INTERNAL}
    result["response_format"] = "compact"
    result["omitted_fields"] = sorted(_INTERNAL.intersection(data))
    result["history_count"] = len(data.get("history") or [])
    if operation == "checkpoint" and response_format == "receipt" and isinstance(submitted_state, dict):
        # Return a lossless top-level delta against the exact request, including
        # normalized defaults, server-side wait reconciliation, and status changes.
        changes = {key: value for key, value in state.items()
                   if key not in submitted_state or submitted_state[key] != value}
        removed = sorted(submitted_state.keys() - state.keys())
        result.pop("state", None)
        result.update(response_format="receipt", state_changes=changes,
                      state_removed_fields=removed, goal_status=state.get("status"),
                      pending_requirement_ids=[r["id"] for r in state.get("requirements", [])
                                               if r.get("status") != "done"])
    result["full_read"] = "manage_work(operation=get, response_format=full)"
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
