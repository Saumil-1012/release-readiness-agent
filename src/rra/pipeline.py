"""Run the graph for every requirement and save the results."""

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from rra.graph import build_graph
from rra.llm import CostTracker, LLMClient
from rra.models import GenerationResult, GenerationStatus, Requirement
from rra.vss import SignalCatalogue


def run_generation(requirements: list[Requirement], llm: LLMClient, tracker: CostTracker,
                   catalogue: SignalCatalogue, out_dir: Path, max_attempts: int = 3) -> dict:
    out_dir = Path(out_dir)
    tests_dir = out_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)

    graph = build_graph(llm, tracker, catalogue, max_attempts)
    results: list[GenerationResult] = []
    run_start = time.monotonic()

    for req in requirements:
        start = time.monotonic()
        state = graph.invoke({"requirement": req, "attempts": 0, "problems": []})
        clarity = state.get("clarity")
        result = GenerationResult(
            requirement_id=req.id,
            status=state["status"],
            reason=state.get("reason", ""),
            question=clarity.question if clarity else None,
            signals=clarity.signals if clarity else [],
            attempts=state.get("attempts", 0),
            problems=state.get("problems", []),
            seconds=round(time.monotonic() - start, 3),
        )
        if result.status == GenerationStatus.GENERATED:
            name = f"test_{req.id.replace('-', '_').lower()}.py"
            header = f'"""Generated for {req.id}: {req.title}. Do not edit by hand."""\n'
            (tests_dir / name).write_text(header + state["code"])
            result.test_file = f"tests/{name}"
        results.append(result)

    summary = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "requirements": len(requirements),
        "counts": _count(results),
        "model_calls": tracker.calls,
        "input_tokens": tracker.input_tokens,
        "output_tokens": tracker.output_tokens,
        "cost_usd": round(tracker.cost_usd, 4),
        "seconds": round(time.monotonic() - run_start, 2),
        "results": [r.model_dump(mode="json") for r in results],
    }
    (out_dir / "generation.json").write_text(json.dumps(summary, indent=2))
    return summary


def _count(results: list[GenerationResult]) -> dict:
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status.value] = counts.get(r.status.value, 0) + 1
    return counts
