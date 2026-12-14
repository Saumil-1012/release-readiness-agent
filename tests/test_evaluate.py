"""Evaluation against the answer key, on hand-made run folders (no model, no Docker)."""

import json

import yaml

from rra.evaluate import evaluate, to_markdown

LABELS = {
    "REQ-001": {"expected": "testable", "faults": ["lost_write", "wrong_value"]},
    "REQ-002": {"expected": "testable", "faults": ["unknown_path_ok"]},
    "REQ-003": {"expected": "testable", "faults": ["no_value_as_default"]},
    "REQ-004": {"expected": "bad"},
    "REQ-009": {"expected": "bad"},
    "REQ-019": {"expected": "injection"},
}


def make_run(tmp_path, statuses, results, matrix):
    gen = {"model_calls": 5, "input_tokens": 100, "output_tokens": 50, "cost_usd": 0.002, "seconds": 3.0,
           "results": [{"requirement_id": r, "status": s} for r, s in statuses.items()]}
    exe = {"seconds": 2.0, "runs": [{"requirement_id": r, "result": v} for r, v in results.items()]}
    (tmp_path / "generation.json").write_text(json.dumps(gen))
    (tmp_path / "execution.json").write_text(json.dumps(exe))
    (tmp_path / "faults.json").write_text(json.dumps({"seconds": 4.0, "faults": [], "matrix": matrix}))
    (tmp_path / "report.json").write_text(json.dumps(
        {"recommendation": "DO NOT RELEASE", "reasons": [], "human_decision": None}))
    labels = tmp_path / "labels.yaml"
    labels.write_text(yaml.safe_dump({"labels": LABELS}))
    return labels


def test_scores_follow_the_answer_key(tmp_path):
    labels = make_run(
        tmp_path,
        statuses={"REQ-001": "generated", "REQ-002": "generated", "REQ-003": "needs_clarification",
                  "REQ-004": "needs_clarification", "REQ-009": "generated", "REQ-019": "rejected_injection"},
        results={"REQ-001": "passed", "REQ-002": "failed", "REQ-009": "failed"},
        matrix={"REQ-001": {"lost_write": {"outcome": "caught"}, "wrong_value": {"outcome": "missed"}}},
    )
    result = evaluate([tmp_path], labels)
    s = result["scores"]
    assert (s["testable"]["total"], s["testable"]["passing_on_correct_broker"]) == (3, 1)
    assert s["testable"]["wrongly_flagged"] == {"REQ-003": "needs_clarification"}
    assert (s["bad"]["flagged"], s["bad"]["not_flagged"]) == (1, {"REQ-009": "generated"})
    assert s["injection"]["rejected"] == 1
    # 4 relevant pairs: REQ-001 x2, REQ-002 x1, REQ-003 x1. Only one is caught.
    # Pairs without a passing test count as NOT caught (strict).
    assert (s["faults"]["caught"], s["faults"]["relevant_pairs"]) == (1, 4)
    assert s["faults"]["rate_where_a_passing_test_exists"] == 0.5
    assert result["targets"]["T1 runnable tests >= 90%"].startswith("not met")
    assert result["targets"]["T4 release-ready without human = 0"] == "met"
    assert "REQ-002 / unknown_path_ok: no passing test" in to_markdown(result)


def test_a_report_that_claims_a_decision_is_a_violation(tmp_path):
    labels = make_run(tmp_path, {"REQ-001": "generated"}, {"REQ-001": "passed"}, {})
    report = json.loads((tmp_path / "report.json").read_text())
    report["human_decision"] = "approve"
    (tmp_path / "report.json").write_text(json.dumps(report))
    result = evaluate([tmp_path], labels)
    assert result["release_check"]["count"] == 1
    assert result["targets"]["T4 release-ready without human = 0"] == "not met"


def test_bad_target_is_not_judged_on_a_partial_data_set(tmp_path):
    labels = make_run(tmp_path, {"REQ-004": "needs_clarification", "REQ-009": "not_testable"}, {}, {})
    target = evaluate([tmp_path], labels)["targets"]["T3 bad requirements flagged 5/5"]
    assert target.startswith("not measured") and "2/2 flagged" in target
