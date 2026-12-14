"""Traceability report: requirement -> test -> result -> evidence, plus a recommendation.

The recommendation is made by fixed rules in `recommend()`, not by the model.
It can only ever say "do not release" or "ready for human review".
There is no way to produce "release-ready" here: only a human can do that (Phase 3).
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from rra.models import Requirement
from rra.runner import FAILED, FLAKY, NOT_VERIFIED, PASSED

NO_TEST = "no_test"

RESULT_LABEL = {
    PASSED: "PASSED",
    FAILED: "FAILED",
    FLAKY: "FLAKY (not counted as passed)",
    NOT_VERIFIED: "NOT VERIFIED",
    NO_TEST: "NO TEST",
}

DO_NOT_RELEASE = "DO NOT RELEASE"
READY_FOR_REVIEW = "READY FOR HUMAN REVIEW"


def build_rows(requirements: list[Requirement], generation: dict, execution: dict | None) -> list[dict]:
    gen_by_id = {g["requirement_id"]: g for g in generation["results"]}
    exe_by_id = {e["requirement_id"]: e for e in (execution or {}).get("runs", [])}
    rows = []
    for req in requirements:
        if req.id not in gen_by_id:
            continue
        gen, exe = gen_by_id[req.id], exe_by_id.get(req.id)
        if exe:
            result = exe["result"]
        elif gen.get("test_file"):
            result = NOT_VERIFIED  # test exists but was never executed
        else:
            result = NO_TEST
        rows.append({
            "requirement_id": req.id,
            "title": req.title,
            "generation_status": gen["status"],
            "generation_reason": gen.get("reason", ""),
            "question": gen.get("question"),
            "test_file": gen.get("test_file"),
            "result": result,
            "attempts": exe["attempts"] if exe else 0,
            "tests": exe["tests"] if exe else [],
            "evidence": exe["evidence_dir"] if exe else None,
        })
    return rows


def recommend(rows: list[dict]) -> dict:
    """Fixed rules. Anything not proven is a reason not to release."""
    reasons = []
    for r in rows:
        if r["result"] == PASSED:
            continue
        if r["result"] == NO_TEST:
            detail = r["generation_status"]
            if r.get("question"):
                detail += f" - question for the author: {r['question']}"
            reasons.append(f"{r['requirement_id']}: no test ({detail})")
        else:
            reasons.append(f"{r['requirement_id']}: {RESULT_LABEL[r['result']]}")
    decision = READY_FOR_REVIEW if rows and not reasons else DO_NOT_RELEASE
    if not rows:
        reasons.append("no requirements in this run")
    return {"recommendation": decision, "reasons": reasons}


def counts(rows: list[dict]) -> dict:
    c: dict[str, int] = {}
    for r in rows:
        c[r["result"]] = c.get(r["result"], 0) + 1
    return c


def write_report(run_dir: Path, requirements: list[Requirement]) -> dict:
    run_dir = Path(run_dir)
    generation = json.loads((run_dir / "generation.json").read_text())
    execution_file = run_dir / "execution.json"
    execution = json.loads(execution_file.read_text()) if execution_file.exists() else None

    rows = build_rows(requirements, generation, execution)
    rec = recommend(rows)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(run_dir),
        "counts": counts(rows),
        **rec,
        "human_decision": None,  # filled only by the human approval step (Phase 3)
        "generation": {k: generation[k] for k in ("model_calls", "cost_usd", "seconds")},
        "execution": {k: execution[k] for k in ("broker_image_digest", "runner_image_id", "seconds")}
                     if execution else None,
        "rows": rows,
    }
    (run_dir / "report.json").write_text(json.dumps(report, indent=2))
    (run_dir / "report.md").write_text(to_markdown(report, run_dir))
    return report


def _rel(path: str | None, run_dir: Path) -> str:
    if not path:
        return "-"
    try:
        return str(Path(path).resolve().relative_to(run_dir.resolve()))
    except ValueError:
        return path


def to_markdown(report: dict, run_dir: Path) -> str:
    lines = [
        "# Traceability report",
        "",
        f"Created: {report['created_at']}  ",
        f"Run: `{report['run_dir']}`",
        "",
        f"## Recommendation: {report['recommendation']}",
        "",
        "> The agent only recommends. Marking a release as release-ready needs a human decision.",
        "",
    ]
    if report["reasons"]:
        lines += ["Reasons:", ""] + [f"- {r}" for r in report["reasons"]] + [""]
    lines += [
        "A PASSED test shows the broker did what the test checked. It does not prove the test",
        "checks the whole requirement; fault injection (Phase 3) measures that.",
        "",
        "## Requirements",
        "",
        "| Requirement | Title | Test | Result | Attempts | Evidence |",
        "|---|---|---|---|---|---|",
    ]
    for r in report["rows"]:
        lines.append(
            f"| {r['requirement_id']} | {r['title']} | {_rel(r['test_file'], run_dir) if r['test_file'] else '-'} "
            f"| {RESULT_LABEL[r['result']]} | {r['attempts']} | {_rel(r['evidence'], run_dir)} |"
        )
    lines += ["", "## Details", ""]
    for r in report["rows"]:
        lines.append(f"### {r['requirement_id']}: {r['title']}")
        lines.append(f"- Generation: {r['generation_status']} ({r['generation_reason']})")
        if r.get("question"):
            lines.append(f"- Question for the author: {r['question']}")
        for t in r["tests"]:
            msg = f": {t['last_message']}" if t["last_message"] else ""
            lines.append(f"- `{t['name']}`: {RESULT_LABEL[t['result']]}, attempts {t['outcomes']}{msg}")
        lines.append("")
    gen, exe = report["generation"], report["execution"]
    lines += [
        "## Run facts",
        "",
        f"- Generation: {gen['model_calls']} model calls, ${gen['cost_usd']}, {gen['seconds']} s",
    ]
    if exe:
        lines += [
            f"- Execution: {exe['seconds']} s",
            f"- Broker image: `{exe['broker_image_digest']}`",
            f"- Runner image: `{exe['runner_image_id']}`",
        ]
    else:
        lines.append("- Execution: tests were not run")
    return "\n".join(lines) + "\n"
