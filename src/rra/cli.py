"""Command line entry point.

    python -m rra.cli check-requirements
    python -m rra.cli generate --split dev            # write tests (uses the model)
    python -m rra.cli execute --run runs/<folder>     # run them in Docker + write report
    python -m rra.cli faults  --run runs/<folder>     # run passing tests under injected faults
    python -m rra.cli report  --run runs/<folder>     # rewrite the report only
    python -m rra.cli decide  --run runs/<folder>     # a human approves or rejects (terminal only)
    python -m rra.cli status  --run runs/<folder>     # release status of a run
    python -m rra.cli evaluate --run A --run B        # score runs against the answer key
    python -m rra.cli all --split dev                 # generate + execute + report
    python -m rra.cli workers --run runs/<folder>     # execute + faults in the worker image
    python -m rra.cli cloud-run --split dev           # start a run on AWS (AgentCore + ECS)
    python -m rra.cli cloud-status --run-id <id>      # stage of a cloud run
    python -m rra.cli cloud-fetch  --run-id <id>      # download it to runs/cloud-<id>
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from rra.config import LABELS_FILE, PROJECT_ROOT, REQUIREMENTS_FILE, VSS_FILE, load_settings
from rra.llm import CostTracker, make_llm
from rra.pipeline import run_generation
from rra.requirements import load_labels, load_requirements
from rra.vss import SignalCatalogue


def check_requirements() -> int:
    reqs = load_requirements(REQUIREMENTS_FILE)
    labels = load_labels(LABELS_FILE)
    catalogue = SignalCatalogue.from_file(VSS_FILE)
    print(f"{len(reqs)} requirements, {len(catalogue.signals)} VSS signals")
    for r in reqs:
        unknown = [s for s in catalogue.find_mentions(r.text) if not catalogue.exists(s)]
        note = f"  unknown paths: {unknown}" if unknown else ""
        print(f"{r.id} [{r.split:4}] expected={labels[r.id]['expected']:9} {r.title}{note}")
    return 0


def execute(run: str) -> int:
    from rra.runner import DockerRunner, run_all

    execution = run_all(Path(run), DockerRunner())
    print(f"Executed {len(execution['runs'])} test files in {execution['seconds']} s")
    return report(run)


def faults(run: str) -> int:
    from rra.runner import DockerRunner, run_faults

    result = run_faults(Path(run), DockerRunner())
    print(f"Ran {len(result['faults'])} faults on {len(result['matrix'])} passing requirements "
          f"in {result['seconds']} s")
    return report(run)


def workers(run: str) -> int:
    """Execute + fault-test with the Phase 4 worker image (no network), same outputs."""
    from rra.jobs import LocalWorkerExecutor, run_with_workers

    result = run_with_workers(Path(run), LocalWorkerExecutor())
    print(f"Ran {result['jobs']} worker jobs in {result['seconds']} s")
    return report(run)


def _cloud_env() -> tuple[str, str]:
    """Region and bucket of the deployed stack (from .env or `terraform output`)."""
    import os

    from rra.config import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env.cloud")   # written by `make cloud-env`
    load_dotenv()
    return os.environ["RRA_AWS_REGION"], os.environ["RRA_BUCKET"]


def cloud_run(split: str) -> int:
    """Ask the AgentCore agent to start a run. Returns at once; the run continues in AWS."""
    import json
    import os
    import uuid

    import boto3

    region, _ = _cloud_env()
    client = boto3.client("bedrock-agentcore", region_name=region)
    resp = client.invoke_agent_runtime(
        agentRuntimeArn=os.environ["RRA_AGENT_RUNTIME_ARN"],
        runtimeSessionId=f"rra-{uuid.uuid4().hex}",        # 36 chars, the API needs >= 33
        contentType="application/json", accept="application/json",
        payload=json.dumps({"action": "start", "split": split}).encode())
    answer = json.loads(resp["response"].read())
    print(json.dumps(answer, indent=2))
    return 0 if "run_id" in answer else 1


def cloud_status(run_id: str) -> int:
    import json

    from rra.cloud import s3_client

    region, bucket = _cloud_env()
    obj = s3_client(region).get_object(Bucket=bucket, Key=f"runs/{run_id}/status.json")
    print(json.dumps(json.loads(obj["Body"].read()), indent=2))
    return 0


def cloud_fetch(run_id: str) -> int:
    """Download a finished cloud run. The human decision is then made locally (rra decide)."""
    from rra.cloud import download_run, s3_client

    region, bucket = _cloud_env()
    dest = PROJECT_ROOT / "runs" / f"cloud-{run_id}"
    count = download_run(s3_client(region), bucket, run_id, dest)
    if count == 0:
        print(f"No results for {run_id} yet (see: rra cloud-status --run-id {run_id})")
        return 1
    print(f"Downloaded {count} files to {dest}")
    return status(str(dest))


def decide(run: str) -> int:
    from rra.approval import DecisionError, interactive_decide, release_status

    try:
        record = interactive_decide(Path(run), is_terminal=sys.stdin.isatty())
    except DecisionError as exc:
        print(f"No decision recorded: {exc}")
        return 1
    print(f"Recorded: {record['decision']} by {record['reviewer']}")
    print(f"Release status: {release_status(Path(run))}")
    return 0


def status(run: str) -> int:
    from rra.approval import release_status

    print(release_status(Path(run)))
    return 0


def evaluate(runs: list[str], out: str) -> int:
    from rra.evaluate import write_evaluation

    result = write_evaluation([Path(r) for r in runs], Path(out))
    for name, outcome in result["targets"].items():
        print(f"{name}: {outcome}")
    print(f"Written to {Path(out) / 'evaluation.md'}")
    return 0


def report(run: str) -> int:
    from rra.report import write_report

    rep = write_report(Path(run), load_requirements(REQUIREMENTS_FILE))
    print(f"Result counts: {rep['counts']}")
    print(f"Recommendation: {rep['recommendation']}")
    for reason in rep["reasons"]:
        print(f"  - {reason}")
    print(f"Report: {Path(run) / 'report.md'}")
    return 0


def generate(split: str, out: str | None) -> int:
    settings = load_settings()
    reqs = load_requirements(REQUIREMENTS_FILE, split=split)
    catalogue = SignalCatalogue.from_file(VSS_FILE)
    tracker = CostTracker(settings.max_cost_usd, settings.max_calls,
                          settings.input_price_per_mtok, settings.output_price_per_mtok)
    out_dir = Path(out) if out else PROJECT_ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")

    summary = run_generation(reqs, make_llm(settings), tracker, catalogue, out_dir,
                             settings.max_attempts)
    print(f"Run saved to {out_dir}")
    print(f"Counts: {summary['counts']}")
    print(f"Model calls: {summary['model_calls']}, cost: ${summary['cost_usd']}, "
          f"time: {summary['seconds']} s")
    return str(out_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rra", description="Release Readiness Agent")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-requirements", help="list requirements and check signal names")
    gen = sub.add_parser("generate", help="generate pytest tests for requirements")
    gen.add_argument("--split", choices=["dev", "eval"], default="dev")
    gen.add_argument("--out", help="output folder (default: runs/<timestamp>)")
    for name, text in (("execute", "run generated tests in Docker and write the report"),
                       ("faults", "run passing tests under every injected fault, update the report"),
                       ("workers", "execute + faults with the worker image, no network"),
                       ("report", "write the traceability report again"),
                       ("decide", "a human approves or rejects a run (interactive terminal only)"),
                       ("status", "show whether a run is release-ready")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--run", required=True, help="a runs/<folder> made by 'generate'")
    ev = sub.add_parser("evaluate", help="score runs against the answer key (labels)")
    ev.add_argument("--run", action="append", required=True, help="run folder; repeat for several")
    ev.add_argument("--out", default="runs/evaluation")
    cloud = sub.add_parser("cloud-run", help="start a run on AWS (AgentCore agent + ECS workers)")
    cloud.add_argument("--split", choices=["dev", "eval"], default="dev")
    for name, text in (("cloud-status", "show the stage of a cloud run"),
                       ("cloud-fetch", "download a finished cloud run to runs/cloud-<id>")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--run-id", required=True)
    everything = sub.add_parser("all", help="generate + execute + faults + report")
    everything.add_argument("--split", choices=["dev", "eval"], default="dev")
    everything.add_argument("--out")
    args = parser.parse_args(argv)

    if args.command == "check-requirements":
        return check_requirements()
    if args.command == "generate":
        generate(args.split, args.out)
        return 0
    if args.command == "execute":
        return execute(args.run)
    if args.command == "faults":
        return faults(args.run)
    if args.command == "workers":
        return workers(args.run)
    if args.command == "report":
        return report(args.run)
    if args.command == "decide":
        return decide(args.run)
    if args.command == "status":
        return status(args.run)
    if args.command == "cloud-run":
        return cloud_run(args.split)
    if args.command == "cloud-status":
        return cloud_status(args.run_id)
    if args.command == "cloud-fetch":
        return cloud_fetch(args.run_id)
    if args.command == "evaluate":
        return evaluate(args.run, args.out)
    run = generate(args.split, args.out)
    execute(run)
    return faults(run)


if __name__ == "__main__":
    sys.exit(main())
