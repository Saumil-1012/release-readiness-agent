"""Human approval (failure mode 8): nothing becomes release-ready without a person."""

import ast
import json
from pathlib import Path

import pytest

from rra import approval as A
from rra.report import DO_NOT_RELEASE, READY_FOR_REVIEW

SRC = Path(__file__).resolve().parents[1] / "src" / "rra"


def make_run(tmp_path, recommendation=READY_FOR_REVIEW):
    report = {"recommendation": recommendation, "reasons": [], "human_decision": None, "rows": []}
    (tmp_path / "report.json").write_text(json.dumps(report))
    return tmp_path


def decide(run, decision="approve", override=False, log=None):
    return A.record_decision(run, decision, "Jane Reviewer", "checked the evidence", override,
                             log_file=log or run / "log.jsonl")


def test_new_run_is_only_awaiting_a_decision(tmp_path):
    assert A.release_status(make_run(tmp_path)) == A.AWAITING


def test_no_report_is_not_release_ready(tmp_path):
    assert A.release_status(tmp_path) == A.NO_REPORT


def test_human_approval_makes_it_release_ready_and_is_logged(tmp_path):
    run = make_run(tmp_path)
    record = decide(run)
    assert A.release_status(run) == A.RELEASE_READY
    log_lines = (run / "log.jsonl").read_text().splitlines()
    assert json.loads(log_lines[-1])["report_sha256"] == record["report_sha256"]


def test_log_is_append_only(tmp_path):
    run = make_run(tmp_path)
    decide(run, "reject")
    decide(run, "approve")
    decisions = [json.loads(line)["decision"] for line in (run / "log.jsonl").read_text().splitlines()]
    assert decisions == ["reject", "approve"]


def test_rejection_is_not_release_ready(tmp_path):
    run = make_run(tmp_path)
    decide(run, "reject")
    assert A.release_status(run) == A.REJECTED


def test_changed_report_invalidates_the_approval(tmp_path):
    run = make_run(tmp_path)
    decide(run)
    report = json.loads((run / "report.json").read_text())
    report["reasons"].append("edited after approval")
    (run / "report.json").write_text(json.dumps(report))
    assert A.release_status(run) == A.STALE


def test_approving_against_recommendation_needs_override(tmp_path):
    run = make_run(tmp_path, DO_NOT_RELEASE)
    with pytest.raises(A.DecisionError):
        decide(run)
    record = decide(run, override=True)
    assert record["overrode_recommendation"] is True


@pytest.mark.parametrize("reviewer, comment", [("", "ok"), ("Jane", " ")])
def test_reviewer_and_comment_are_required(tmp_path, reviewer, comment):
    with pytest.raises(A.DecisionError):
        A.record_decision(make_run(tmp_path), "approve", reviewer, comment, log_file=tmp_path / "l")


def test_no_terminal_no_decision(tmp_path):
    """Scripts, CI and the agent have no interactive terminal, so they cannot decide."""
    with pytest.raises(A.DecisionError):
        A.interactive_decide(make_run(tmp_path), ask=lambda _: "approve", is_terminal=False)
    assert not (tmp_path / "decision.json").exists()


def test_interactive_override_must_be_typed_exactly(tmp_path, monkeypatch):
    run = make_run(tmp_path, DO_NOT_RELEASE)
    monkeypatch.setattr(A, "DECISION_LOG", tmp_path / "log.jsonl")
    answers = iter(["approve", "Jane", "looks fine", "yes"])  # "yes" is not "OVERRIDE"
    with pytest.raises(A.DecisionError):
        A.interactive_decide(run, ask=lambda _: next(answers), is_terminal=True)
    assert A.release_status(run) == A.AWAITING


def _calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and getattr(n.func, "attr", getattr(n.func, "id", None)) == name]


def test_only_the_decide_command_can_record_a_decision():
    """No pipeline, runner, report or evaluation code calls the decision functions."""
    for f in SRC.glob("*.py"):
        tree = ast.parse(f.read_text())
        for name in ("record_decision", "interactive_decide"):
            if _calls(tree, name):
                assert (f.name, name) in {("approval.py", "record_decision"), ("cli.py", "interactive_decide")}, f.name


def test_release_ready_text_only_lives_in_approval():
    for f in SRC.glob("*.py"):
        if f.name != "approval.py":
            assert "RELEASE-READY" not in f.read_text().replace("NOT RELEASE-READY", ""), f.name
