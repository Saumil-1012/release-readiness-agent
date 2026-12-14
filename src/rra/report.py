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


def build_rows(requirements: list[Requirement], generation: dict, execution: dict | None,
               faults: dict | None = None) -> list[dict]:
    gen_by_id = {g["requirement_id"]: g for g in generation["results"]}
    exe_by_id = {e["requirement_id"]: e for e in (execution or {}).get("runs", [])}
    fault_by_id = (faults or {}).get("matrix", {})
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
            "faults": fault_by_id.get(req.id),
        })
    return rows


def recommend(rows: list[dict]) -> dict:
    """Fixed rules. Anything not proven is a reason not to release."""
    reasons = []
    for r in rows:
        if r["result"] == PASSED:
            caught, run = fault_counts(r)
            if run and caught == 0:
                reasons.append(f"{r['requirement_id']}: test passed but caught none of {run} injected "
                               "faults (it may not check the requirement)")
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


def fault_counts(row: dict) -> tuple[int, int]:
    """(faults caught, faults run) for one requirement; not_verified runs are not counted."""
    results = [f["outcome"] for f in (row.get("faults") or {}).values()]
    run = [o for o in results if o != NOT_VERIFIED]
    return sum(o == "caught" for o in run), len(run)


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
    faults_file = run_dir / "faults.json"
    faults = json.loads(faults_file.read_text()) if faults_file.exists() else None

    rows = build_rows(requirements, generation, execution, faults)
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
        "fault_injection": {"seconds": faults["seconds"], "faults": faults["faults"]} if faults else None,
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
        "checks the whole requirement. \"Faults caught\" shows how many of the deliberately broken",
        "behaviours (listed at the end) made the test fail. Most faults break behaviour a given",
        "requirement does not mention, so a good test catches only a few; 0 means the test",
        "probably checks nothing. Which faults *should* be caught is scored by `rra evaluate`.",
        "",
        "## Requirements",
        "",
        "| Requirement | Title | Test | Result | Attempts | Faults caught | Evidence |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in report["rows"]:
        caught, run = fault_counts(r)
        fault_cell = f"{caught} / {run}" if run else "-"
        lines.append(
            f"| {r['requirement_id']} | {r['title']} | {_rel(r['test_file'], run_dir) if r['test_file'] else '-'} "
            f"| {RESULT_LABEL[r['result']]} | {r['attempts']} | {fault_cell} | {_rel(r['evidence'], run_dir)} |"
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
        if r.get("faults"):
            caught = [f for f, v in r["faults"].items() if v["outcome"] == "caught"]
            missed = [f for f, v in r["faults"].items() if v["outcome"] == "missed"]
            lines.append(f"- Faults caught: {', '.join(caught) or 'none'}")
            lines.append(f"- Faults not caught: {', '.join(missed) or 'none'}")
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
    if report.get("fault_injection"):
        from rra.faults import FAULTS

        lines += [f"- Fault injection: {report['fault_injection']['seconds']} s", "", "## Injected faults", ""]
        lines += [f"- `{name}`: {FAULTS[name]}" for name in report["fault_injection"]["faults"]]
    return "\n".join(lines) + "\n"
