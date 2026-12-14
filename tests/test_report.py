"""Traceability report and recommendation rules (failure mode 8: no release-ready without a human)."""

import json

from rra.report import DO_NOT_RELEASE, READY_FOR_REVIEW, build_rows, recommend, write_report


def gen(results):
    return {"model_calls": 3, "cost_usd": 0.001, "seconds": 1.0, "results": results}


def g(req_id, status="generated", test_file=None, question=None):
    return {"requirement_id": req_id, "status": status, "reason": "r", "question": question,
            "test_file": test_file if status == "generated" else None}


def e(req_id, result):
    return {"requirement_id": req_id, "result": result, "attempts": 1, "tests": [],
            "evidence_dir": f"/x/evidence/{req_id}"}


def test_all_passed_is_only_ready_for_human_review(reqs):
    rows = build_rows([reqs["REQ-001"], reqs["REQ-002"]],
                      gen([g("REQ-001", test_file="tests/a.py"), g("REQ-002", test_file="tests/b.py")]),
                      {"runs": [e("REQ-001", "passed"), e("REQ-002", "passed")]})
    rec = recommend(rows)
    assert rec["recommendation"] == READY_FOR_REVIEW
    assert "release-ready" not in rec["recommendation"].lower().replace(" ", "-")


def test_any_gap_blocks_release(reqs):
    rows = build_rows(
        [reqs["REQ-001"], reqs["REQ-004"], reqs["REQ-005"], reqs["REQ-006"]],
        gen([g("REQ-001", test_file="t1"), g("REQ-004", "needs_clarification", question="How fast?"),
             g("REQ-005", test_file="t5"), g("REQ-006", test_file="t6")]),
        {"runs": [e("REQ-001", "passed"), e("REQ-005", "flaky")]})  # REQ-006 never executed
    rec = recommend(rows)
    assert rec["recommendation"] == DO_NOT_RELEASE
    text = " | ".join(rec["reasons"])
    assert "REQ-004: no test (needs_clarification - question for the author: How fast?)" in text
    assert "REQ-005: FLAKY" in text
    assert "REQ-006: NOT VERIFIED" in text  # a test that was never run is not a pass


def test_empty_run_is_not_ready():
    assert recommend([])["recommendation"] == DO_NOT_RELEASE


def test_report_files_link_requirement_test_result_evidence(reqs, tmp_path):
    (tmp_path / "generation.json").write_text(json.dumps(gen([g("REQ-001", test_file="tests/test_req_001.py")])))
    (tmp_path / "execution.json").write_text(json.dumps({
        "broker_image_digest": "ghcr.io/x@sha256:abc", "runner_image_id": "sha256:def", "seconds": 2.0,
        "runs": [e("REQ-001", "passed") | {"evidence_dir": str(tmp_path / "evidence/REQ-001")}]}))
    report = write_report(tmp_path, [reqs["REQ-001"]])
    md = (tmp_path / "report.md").read_text()
    assert "| REQ-001 | Current value round trip for vehicle speed | tests/test_req_001.py | PASSED | 1 | - | evidence/REQ-001 |" in md
    assert report["human_decision"] is None
    assert "sha256:abc" in md
