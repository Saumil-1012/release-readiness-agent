"""Human approval: the ONLY place where a release can become release-ready (failure mode 8).

How it works:
- A person runs `rra decide --run <folder>` in a terminal. The command refuses to run without
  an interactive terminal, so scripts, CI jobs and the agent itself cannot approve.
- The decision is bound to the SHA-256 of report.json. If the report changes afterwards,
  the approval no longer counts.
- Approving against a "DO NOT RELEASE" recommendation is allowed (the human has the final
  word) but must be typed explicitly and is recorded as an override.
- Every decision is written to <run>/decision.json and appended to runs/decisions.jsonl,
  an append-only log.

`release_status()` is how everything else asks "is this release-ready?".
"""

import getpass
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from rra.config import PROJECT_ROOT
from rra.report import READY_FOR_REVIEW

APPROVE, REJECT = "approve", "reject"
DECISION_LOG = PROJECT_ROOT / "runs" / "decisions.jsonl"

RELEASE_READY = "RELEASE-READY"
REJECTED = "REJECTED"
AWAITING = "AWAITING HUMAN DECISION"
STALE = "NOT RELEASE-READY: report changed after the decision"
NO_REPORT = "NOT RELEASE-READY: no report"


class DecisionError(Exception):
    pass


def report_hash(run_dir: Path) -> str:
    return hashlib.sha256((Path(run_dir) / "report.json").read_bytes()).hexdigest()


def record_decision(run_dir: Path, decision: str, reviewer: str, comment: str,
                    override: bool = False, log_file: Path = DECISION_LOG) -> dict:
    """Store a human decision. Called only by the interactive `decide` command."""
    run_dir = Path(run_dir)
    if decision not in (APPROVE, REJECT):
        raise DecisionError(f"decision must be '{APPROVE}' or '{REJECT}'")
    if not reviewer.strip() or not comment.strip():
        raise DecisionError("reviewer name and comment are required")
    if not (run_dir / "report.json").exists():
        raise DecisionError("no report.json in this run; run 'rra execute' first")

    report = json.loads((run_dir / "report.json").read_text())
    against_recommendation = decision == APPROVE and report["recommendation"] != READY_FOR_REVIEW
    if against_recommendation and not override:
        raise DecisionError("the recommendation is not 'ready for human review'; "
                            "approving needs an explicit override")

    record = {
        "run_dir": str(run_dir),
        "decision": decision,
        "reviewer": reviewer.strip(),
        "os_user": getpass.getuser(),
        "comment": comment.strip(),
        "recommendation": report["recommendation"],
        "overrode_recommendation": against_recommendation,
        "report_sha256": report_hash(run_dir),
        "decided_at": datetime.now(timezone.utc).isoformat(),
    }
    (run_dir / "decision.json").write_text(json.dumps(record, indent=2))
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("a") as log:
        log.write(json.dumps(record) + "\n")
    return record


def release_status(run_dir: Path) -> str:
    run_dir = Path(run_dir)
    if not (run_dir / "report.json").exists():
        return NO_REPORT
    decision_file = run_dir / "decision.json"
    if not decision_file.exists():
        return AWAITING
    decision = json.loads(decision_file.read_text())
    if decision.get("report_sha256") != report_hash(run_dir):
        return STALE
    return RELEASE_READY if decision.get("decision") == APPROVE else REJECTED


def interactive_decide(run_dir: Path, ask=input, is_terminal: bool = False) -> dict:
    """The terminal dialogue. `ask` and `is_terminal` are injectable for unit tests."""
    if not is_terminal:
        raise DecisionError("a decision needs a person at an interactive terminal")
    report = json.loads((Path(run_dir) / "report.json").read_text())
    print(f"Recommendation: {report['recommendation']}")
    for reason in report["reasons"]:
        print(f"  - {reason}")
    print(f"Full report: {Path(run_dir) / 'report.md'}")

    decision = ask("Decision [approve/reject]: ").strip().lower()
    reviewer = ask("Your name: ")
    comment = ask("Reason for the decision: ")
    override = False
    if decision == APPROVE and report["recommendation"] != READY_FOR_REVIEW:
        typed = ask("The agent recommends NOT to release. Type OVERRIDE to approve anyway: ")
        override = typed.strip() == "OVERRIDE"
    return record_decision(run_dir, decision, reviewer, comment, override)
