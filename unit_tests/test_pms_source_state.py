from ttakkari.pms.source_state import MAX_SOURCES, merge_source_index, source_signals


def observation(source, commit, reviewed=False, plan="plan-a", at="2026-12-12"):
    return {"kind": "source_revision", "source": source, "commit": commit,
            "reviewed": reviewed, "plan_revision": plan, "recorded_at": at}


def test_review_baseline_survives_unrelated_activity_and_new_observation():
    index, truncated = merge_source_index([], [observation("repo", "a", True)])
    index, truncated = merge_source_index(index, [{"kind": "finding"}] * 100,
                                          truncated=truncated)
    assert source_signals(index, "plan-a")[0]["health"] == "matches"
    assert source_signals(index, "plan-b")[0]["health"] == "plan_changed"
    index, truncated = merge_source_index(index, [observation("repo", "b")],
                                          truncated=truncated)
    row = source_signals(index, "plan-a")[0]
    assert row["health"] == "revision_changed"
    assert row["reviewed_commit"] == "a"
    assert not truncated


def test_index_bounded_and_evicted_review_not_inferred():
    index, truncated = merge_source_index([], [
        observation(str(i), "a", True) for i in range(MAX_SOURCES + 1)
    ])
    assert truncated and len(index) == MAX_SOURCES
    assert "0" not in {item["source"] for item in index}
    index, truncated = merge_source_index(index, [observation("0", "a")],
                                          truncated=truncated)
    signals = source_signals(index, "plan-a")
    assert signals[0]["source"] == "0" and signals[0]["health"] == "unreviewed"
    assert len(index) == MAX_SOURCES and truncated


def test_review_updates_source_in_arrival_order_without_mutating_input():
    index, truncated = merge_source_index([], [
        observation("first", "a", True), observation("second", "b", True)
    ])
    updated, _ = merge_source_index(index, [observation("first", "c", True, "plan-b")])
    assert [s["source"] for s in source_signals(updated, "plan-b")] == ["first", "second"]
    assert source_signals(updated, "plan-b")[0]["health"] == "matches"
    assert source_signals(index, "plan-a")[1]["commit"] == "a"
    assert not truncated
