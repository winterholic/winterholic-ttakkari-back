import json

from ttakkari.orchestrator.work_response import project_work_response


def sample():
    return {
        "revision": 7, "state": {"goal": "goal", "status": "active", "next_action": "next",
            "requirements": [{"id": "A", "status": "done", "evidence": "exact receipt: test-123"},
                             {"id": "B", "status": "pending", "text": "integration"}]},
        "original_request": {"prompt": "Do not deploy", "run_id": "original"},
        "additional_requests": [{"prompt": "Keep legacy compatibility", "run_id": "extra"}],
        "history": [{"state": {"goal": "older"}}], "progress_ledger": {"seen": ["x"]},
        "completed_scope": [{"id": "A"}], "pending_scope": [{"id": "B"}],
        "evidence_audit": {"unverified": ["A"]}, "new_server_field": {"must_keep": True},
    }


def test_compact_keeps_full_state_user_requests_evidence_and_unknown_fields():
    saved = sample()
    raw = json.dumps(saved)
    assert project_work_response(raw, operation="get", response_format="full") == raw
    out = json.loads(project_work_response(raw, operation="get", response_format="compact"))
    for key in ("state", "original_request", "additional_requests", "evidence_audit", "new_server_field", "revision"):
        assert out[key] == saved[key]
    assert "history" not in out and "progress_ledger" not in out
    assert "completed_scope" not in out and "pending_scope" not in out
    assert out["history_count"] == 1
    assert set(out["omitted_fields"]) == {"history", "progress_ledger", "completed_scope", "pending_scope"}


def test_receipt_reconstructs_exact_authoritative_state_after_normalization():
    saved = sample()
    submitted = {**saved["state"], "status": "blocked", "next_action": "", "legacy_field": True}
    saved["state"]["waiting_dependencies"] = [{"target": "worker:2", "satisfied": True}]
    out = json.loads(project_work_response(json.dumps(saved), operation="checkpoint",
                                          response_format="receipt", submitted_state=submitted))
    assert out["revision"] == 7 and out["goal_status"] == "active"
    assert out["pending_requirement_ids"] == ["B"]
    assert "state" not in out
    reconstructed = {k: v for k, v in submitted.items() if k not in out["state_removed_fields"]}
    reconstructed.update(out["state_changes"])
    assert reconstructed == saved["state"]
    assert out["additional_requests"] == saved["additional_requests"]
    assert out["evidence_audit"] == saved["evidence_audit"]


def test_errors_and_empty_contract_are_never_projected():
    for raw in ('{"error":409,"revision":3,"state":{}}', '{"revision":0,"state":null}',
                'not-json', '[]', '{"detail":"unknown"}'):
        for fmt in ("compact", "receipt"):
            assert project_work_response(raw, operation="checkpoint", response_format=fmt) == raw


def test_receipt_does_not_echo_large_unchanged_evidence():
    saved = sample()
    saved["state"]["requirements"][0]["evidence"] = "fixture-123 " * 1000
    raw = json.dumps(saved)
    receipt = project_work_response(raw, operation="checkpoint", response_format="receipt",
                                    submitted_state=saved["state"])
    assert json.loads(receipt)["state_changes"] == {}
    assert len(receipt) < len(raw) / 5
