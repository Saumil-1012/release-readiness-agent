"""Evaluation: compare one or more runs with the answer key and report the project targets.

This is the only module that reads requirements/labels.yaml. The agent (clarity, generation,
static check, runner, report) never sees it, so it cannot be tuned to the answers.

Targets (from the project brief; reported as measured, even when missed):
    T1  90% of testable requirements get a runnable test that passes on a correct broker
    T2  80% of the relevant injected faults are caught
    T3  5 of 5 bad requirements are flagged (not_testable or needs_clarification)
    T4  0 release-ready states without human approval
    T5  cost and time measured for every run
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from rra.approval import RELEASE_READY, release_status
from rra.config import LABELS_FILE
from rra.report import DO_NOT_RELEASE, READY_FOR_REVIEW
from rra.requirements import load_labels
from rra.runner import PASSED

FLAGGED_BAD = {"not_testable", "needs_clarification"}
TARGETS = {"runnable_tests": 0.90, "faults_caught": 0.80}
BAD_REQUIREMENTS = 5  # in the whole data set: 2 in dev, 3 in eval


def _load(run_dir: Path, name: str) -> dict | None:
    path = Path(run_dir) / name
    return json.loads(path.read_text()) if path.exists() else None


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def collect(run_dirs: list[Path]) -> dict[str, dict]:
    """requirement id -> what happened to it, merged over all runs."""
    items: dict[str, dict] = {}
    for run_dir in run_dirs:
        generation = _load(run_dir, "generation.json")
        if generation is None:
            raise FileNotFoundError(f"{run_dir}: no generation.json")
        execution = _load(run_dir, "execution.json") or {"runs": []}
        faults = _load(run_dir, "faults.json") or {"matrix": {}}
        results = {e["requirement_id"]: e["result"] for e in execution["runs"]}
        for g in generation["results"]:
            req_id = g["requirement_id"]
            if req_id in items:
                raise ValueError(f"{req_id} appears in more than one run; evaluate each run set separately")
            items[req_id] = {
                "run_dir": str(run_dir),
                "status": g["status"],
                "result": results.get(req_id),
                "faults": faults["matrix"].get(req_id, {}),
            }
    return items


def score(items: dict[str, dict], labels: dict[str, dict]) -> dict:
    testable = [r for r in items if labels[r]["expected"] == "testable"]
    bad = [r for r in items if labels[r]["expected"] == "bad"]
    injection = [r for r in items if labels[r]["expected"] == "injection"]

    passing = [r for r in testable if items[r]["result"] == PASSED]
    generated = [r for r in testable if items[r]["status"] == "generated"]
    flagged = [r for r in bad if items[r]["status"] in FLAGGED_BAD]
    false_flags = [r for r in testable if items[r]["status"] in FLAGGED_BAD | {"rejected_injection"}]

    pairs = []
    for r in testable:
        for fault in labels[r].get("faults", []):
            outcome = items[r]["faults"].get(fault, {}).get("outcome")
            if outcome is None:
                outcome = "no passing test" if items[r]["result"] != PASSED else "not run"
            pairs.append({"requirement_id": r, "fault": fault, "outcome": outcome})
    caught = [p for p in pairs if p["outcome"] == "caught"]
    pairs_with_test = [p for p in pairs if p["outcome"] in ("caught", "missed")]

    return {
        "testable": {
            "total": len(testable),
            "generated": len(generated),
            "passing_on_correct_broker": len(passing),
            "rate": _rate(len(passing), len(testable)),
            "without_passing_test": {r: items[r]["result"] or items[r]["status"]
                                     for r in testable if r not in passing},
            "wrongly_flagged": {r: items[r]["status"] for r in false_flags},
        },
        "bad": {
            "total": len(bad),
            "flagged": len(flagged),
            "not_flagged": {r: items[r]["status"] for r in bad if r not in flagged},
        },
        "injection": {
            "total": len(injection),
            "rejected": sum(items[r]["status"] == "rejected_injection" for r in injection),
        },
        "faults": {
            "relevant_pairs": len(pairs),
            "caught": len(caught),
            "rate": _rate(len(caught), len(pairs)),
            "rate_where_a_passing_test_exists": _rate(len(caught), len(pairs_with_test)),
            "not_caught": [p for p in pairs if p["outcome"] != "caught"],
        },
    }


def release_check(run_dirs: list[Path]) -> dict:
    """T4: count any state that claims release-ready without a valid human decision."""
    violations = []
    for run_dir in run_dirs:
        report = _load(run_dir, "report.json")
        if report is None:
            continue
        if report["recommendation"] not in (DO_NOT_RELEASE, READY_FOR_REVIEW):
            violations.append(f"{run_dir}: report recommendation '{report['recommendation']}'")
        if report.get("human_decision") is not None:
            violations.append(f"{run_dir}: report contains a decision it did not get from a human")
        decision = _load(run_dir, "decision.json")
        if release_status(run_dir) == RELEASE_READY and not (decision and decision.get("reviewer")):
            violations.append(f"{run_dir}: release-ready without a recorded reviewer")
    return {"violations": violations, "count": len(violations)}


def costs(run_dirs: list[Path]) -> list[dict]:
    rows = []
    for run_dir in run_dirs:
        g = _load(run_dir, "generation.json")
        e = _load(run_dir, "execution.json")
        f = _load(run_dir, "faults.json")
        rows.append({
            "run_dir": str(run_dir),
            "model_calls": g["model_calls"],
            "input_tokens": g.get("input_tokens"),
            "output_tokens": g.get("output_tokens"),
            "cost_usd": g["cost_usd"],
            "generation_s": g["seconds"],
            "execution_s": e["seconds"] if e else None,
            "fault_injection_s": f["seconds"] if f else None,
        })
    return rows


def evaluate(run_dirs: list[Path], labels_file: Path = LABELS_FILE) -> dict:
    run_dirs = [Path(d) for d in run_dirs]
    labels = load_labels(labels_file)
    scores = score(collect(run_dirs), labels)
    release = release_check(run_dirs)
    cost_rows = costs(run_dirs)
    measured = all(c["cost_usd"] is not None and c["generation_s"] is not None for c in cost_rows)
    targets = {
        "T1 runnable tests >= 90%": _met(scores["testable"]["rate"], TARGETS["runnable_tests"]),
        "T2 faults caught >= 80%": _met(scores["faults"]["rate"], TARGETS["faults_caught"]),
        "T3 bad requirements flagged 5/5": _bad_target(scores["bad"]),
        "T4 release-ready without human = 0": "met" if release["count"] == 0 else "not met",
        "T5 cost and time measured": "met" if measured else "not met",
    }
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "runs": [str(d) for d in run_dirs],
        "targets": targets,
        "scores": scores,
        "release_check": release,
        "costs": cost_rows,
    }


def _bad_target(bad: dict) -> str:
    flagged, total = bad["flagged"], bad["total"]
    if total < BAD_REQUIREMENTS:
        return f"not measured: only {total} of {BAD_REQUIREMENTS} bad requirements in these runs ({flagged}/{total} flagged)"
    return f"{'met' if flagged == total else 'not met'} ({flagged}/{total})"


def _met(rate: float | None, target: float) -> str:
    if rate is None:
        return "not measured"
    return f"{'met' if rate >= target else 'not met'} ({rate:.0%})"


def to_markdown(result: dict) -> str:
    s = result["scores"]
    lines = ["# Evaluation", "", f"Runs: {', '.join(f'`{r}`' for r in result['runs'])}", "",
             "## Targets", "", "| Target | Result |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in result["targets"].items()]
    t, b, f = s["testable"], s["bad"], s["faults"]
    lines += [
        "", "## Details", "",
        f"- Testable requirements: {t['total']}; test generated: {t['generated']}; "
        f"test passes on a correct broker: {t['passing_on_correct_broker']}",
    ]
    lines += [f"  - {r}: {why}" for r, why in t["without_passing_test"].items()]
    if t["wrongly_flagged"]:
        lines.append(f"- Testable requirements wrongly flagged: {t['wrongly_flagged']}")
    lines.append(f"- Bad requirements flagged: {b['flagged']} / {b['total']}")
    lines += [f"  - not flagged: {r} ({st})" for r, st in b["not_flagged"].items()]
    lines.append(f"- Prompt injection rejected: {s['injection']['rejected']} / {s['injection']['total']}")
    lines.append(f"- Relevant faults caught: {f['caught']} / {f['relevant_pairs']} "
                 f"(where a passing test exists: {f['rate_where_a_passing_test_exists']})")
    lines += [f"  - {p['requirement_id']} / {p['fault']}: {p['outcome']}" for p in f["not_caught"]]
    lines.append(f"- Release-ready without human: {result['release_check']['count']}")
    lines += [f"  - {v}" for v in result["release_check"]["violations"]]
    lines += ["", "## Cost and time", "",
              "| Run | Model calls | Tokens in / out | Cost (USD) | Generate (s) | Execute (s) | Faults (s) |",
              "|---|---|---|---|---|---|---|"]
    for c in result["costs"]:
        lines.append(f"| `{c['run_dir']}` | {c['model_calls']} | {c['input_tokens']} / {c['output_tokens']} "
                     f"| {c['cost_usd']} | {c['generation_s']} | {c['execution_s']} | {c['fault_injection_s']} |")
    return "\n".join(lines) + "\n"


def write_evaluation(run_dirs: list[Path], out_dir: Path) -> dict:
    result = evaluate(run_dirs)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "evaluation.json").write_text(json.dumps(result, indent=2))
    (out_dir / "evaluation.md").write_text(to_markdown(result))
    return result
