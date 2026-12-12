import json

from ttakkari.pms.plan_page import fit_plan_page


def page():
    rows = [{"id": f"{i:036d}", "title": '"' * 300, "predecessors": [f"{j:036d}" for j in range(30)]}
            for i in range(8)]
    return {"tasks": rows, "offset": 4, "limit": 8, "returned": 8, "total": 12,
            "project_total": 12, "has_more": False, "next_offset": None,
            "revision": "a" * 64, "plan_revision": "b" * 64, "compact": True}


def test_full_page_unchanged_and_prefix_exact():
    original = page()
    assert fit_plan_page(original, 16000) == original
    result = fit_plan_page(original, 6000)
    assert result is not None and 0 < result["returned"] < 8
    assert result["tasks"] == original["tasks"][:result["returned"]]
    assert result["revision"] == original["revision"]
    assert result["plan_revision"] == original["plan_revision"]
    assert result["has_more"] and result["truncated"]
    assert result["next_offset"] == 4 + result["returned"]
    assert len(json.dumps(result, ensure_ascii=False)) <= 6000
    assert original["returned"] == 8 and original["next_offset"] is None


def test_no_lossy_row_or_nonadvancing_cursor():
    original = page()
    assert fit_plan_page(original, 500) is None
    assert fit_plan_page({**original, "tasks": [], "returned": 0}, 20) is None


def test_already_paginated_rows_preserve_cursor():
    original = {**page(), "has_more": True, "next_offset": 12, "total": 20}
    assert fit_plan_page(original, 16000) == original
    result = fit_plan_page(original, 4000)
    assert result is not None
    assert result["next_offset"] == original["offset"] + result["returned"]
    assert len(result["tasks"][0]["predecessors"]) == 30
