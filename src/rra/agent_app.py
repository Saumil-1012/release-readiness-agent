"""Phase 4: the agent as an HTTP service for Amazon Bedrock AgentCore Runtime.

AgentCore's HTTP contract (checked 2026-12-14, docs: runtime-http-protocol-contract):
    port 8080
    POST /invocations   JSON in, JSON out
    GET  /ping          {"status": "Healthy" | "HealthyBusy"}; HealthyBusy keeps the session
                        alive while background work runs (idle sessions end after 15 min)

A full run takes minutes, longer than one HTTP request should wait, so /invocations starts
the run in a background thread and answers at once with a run_id. Progress goes to S3:

    s3://BUCKET/runs/<run_id>/status.json      stage, timings, errors
    s3://BUCKET/runs/<run_id>/result/...       tests, evidence, report.md, report.json, cost.json

Requests:
    {"action": "start", "split": "dev"}           -> {"run_id": ..., "status": "started"}
    {"action": "status", "run_id": "..."}         -> the status.json content

What the agent can NOT do: approve a release. There is no action for it, the human decision
is made on the reviewer's own machine (rra decide), and the agent's IAM role is denied
writing decision.json anywhere in the bucket (infra/iam.tf).

Only the standard library is used for the server, so every line is easy to explain.
"""

import json
import os
import re
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8080
RUNS_ROOT = Path(os.environ.get("RRA_RUNS_ROOT", "/tmp/runs"))
RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
MAX_BODY_BYTES = 10_000


def log(event: str, **fields) -> None:
    """One JSON object per line: CloudWatch Logs Insights can filter on any field."""
    print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), "event": event, **fields}),
          flush=True)


class Agent:
    """Holds the background run. Pipeline steps are injected so tests need no AWS."""

    def __init__(self, s3, bucket: str, pipeline):
        self.s3, self.bucket, self.pipeline = s3, bucket, pipeline
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.status_changed_at = time.time()

    # ---------------------------------------------------------------- health
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def ping(self) -> dict:
        return {"status": "HealthyBusy" if self.busy() else "Healthy",
                "time_of_last_update": int(self.status_changed_at)}

    # ---------------------------------------------------------------- status in S3
    def put_status(self, run_id: str, **status) -> None:
        body = json.dumps({"run_id": run_id, **status}, indent=2).encode()
        self.s3.put_object(Bucket=self.bucket, Key=f"runs/{run_id}/status.json", Body=body,
                           ContentType="application/json")
        log("run_status", run_id=run_id, stage=status.get("stage"))

    def get_status(self, run_id: str) -> dict:
        if not RUN_ID.match(run_id or ""):
            return {"error": "invalid run_id"}
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=f"runs/{run_id}/status.json")
        except Exception:
            return {"error": "unknown run_id"}
        return json.loads(obj["Body"].read())

    # ---------------------------------------------------------------- actions
    def start(self, split: str) -> dict:
        if split not in ("dev", "eval"):
            return {"error": "split must be 'dev' or 'eval'"}
        with self._lock:
            if self.busy():
                return {"error": "a run is already in progress in this session"}
            run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
            self.put_status(run_id, stage="queued", split=split)
            self._thread = threading.Thread(target=self._run, args=(run_id, split), daemon=True)
            self._thread.start()
            self.status_changed_at = time.time()
        return {"run_id": run_id, "status": "started"}

    def _run(self, run_id: str, split: str) -> None:
        start = time.monotonic()
        run_dir = RUNS_ROOT / run_id
        stage = "generating"
        try:
            self.put_status(run_id, stage=stage, split=split)
            self.pipeline.generate(split, run_dir)
            stage = "testing"
            self.put_status(run_id, stage=stage, split=split)
            tasks = self.pipeline.execute(run_id, run_dir)
            stage = "reporting"
            self.put_status(run_id, stage=stage, split=split)
            summary = self.pipeline.finish(run_id, run_dir, tasks, time.monotonic() - start)
            self.put_status(run_id, stage="done", split=split, **summary,
                            seconds=round(time.monotonic() - start, 1),
                            note="awaiting human decision: run `rra cloud-fetch` then `rra decide`")
        except Exception as exc:
            log("run_failed", run_id=run_id, stage=stage, error=repr(exc),
                trace=traceback.format_exc()[-2000:])
            self.put_status(run_id, stage="failed", failed_during=stage, split=split,
                            error=type(exc).__name__,
                            note="nothing was verified; this run must not be released")
        finally:
            self.status_changed_at = time.time()

    def invoke(self, payload: dict) -> dict:
        action = payload.get("action")
        if action == "start":
            return self.start(payload.get("split", "dev"))
        if action == "status":
            return self.get_status(payload.get("run_id", ""))
        # Anything else (including "approve") is refused: the agent only recommends.
        return {"error": "unknown action; allowed: start, status"}


class CloudPipeline:
    """The real steps: model generation, ECS workers, report, cost, upload."""

    def __init__(self, s3, ecs, config):
        self.s3, self.ecs, self.config = s3, ecs, config
        self.worker_size = (float(os.environ.get("RRA_WORKER_VCPU", "1")),
                            float(os.environ.get("RRA_WORKER_MEMORY_GB", "2")))
        self.agent_size = (float(os.environ.get("RRA_AGENT_VCPU", "2")),
                           float(os.environ.get("RRA_AGENT_MEMORY_GB", "8")))

    def generate(self, split: str, run_dir: Path) -> None:
        from rra.cli import generate
        generate(split, str(run_dir))

    def execute(self, run_id: str, run_dir: Path) -> list[dict]:
        from rra.cloud import EcsExecutor
        from rra.jobs import run_with_workers
        executor = EcsExecutor(self.config, run_id, self.ecs, self.s3)
        run_with_workers(run_dir, executor)
        return executor.task_log

    def finish(self, run_id: str, run_dir: Path, tasks: list[dict], seconds: float) -> dict:
        from rra.cli import report
        from rra.cloud import upload_run
        from rra.costs import run_cost

        report(str(run_dir))
        generation = json.loads((run_dir / "generation.json").read_text())
        model = {k: generation[k] for k in ("model_calls", "input_tokens", "output_tokens",
                                            "cost_usd")}
        cost = run_cost(model, tasks, seconds, self.worker_size, self.agent_size)
        cost["tasks"] = tasks
        (run_dir / "cost.json").write_text(json.dumps(cost, indent=2))
        files = upload_run(self.s3, self.config.bucket, run_id, run_dir)
        rep = json.loads((run_dir / "report.json").read_text())
        log("run_cost", run_id=run_id, total_usd_estimate=cost["total_usd_estimate"],
            model_usd=model["cost_usd"], fargate_task_seconds=cost["fargate"]["task_seconds"])
        return {"recommendation": rep["recommendation"], "counts": rep["counts"],
                "cost_usd_estimate": cost["total_usd_estimate"], "files_uploaded": files}


def make_handler(agent: Agent):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/ping":
                self._send(200, agent.ping())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/invocations":
                self._send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                self._send(413, {"error": "request too large"})
                return
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("payload must be a JSON object")
            except ValueError as exc:
                self._send(400, {"error": f"invalid JSON: {exc}"})
                return
            log("invocation", action=payload.get("action"))
            result = agent.invoke(payload)
            self._send(400 if "error" in result else 200, result)

        def log_message(self, fmt, *args):  # keep logs JSON-only (pings are frequent)
            pass

    return Handler


def main() -> None:
    import boto3

    from rra.cloud import CloudConfig, s3_client

    config = CloudConfig.from_env(os.environ)
    s3 = s3_client(config.region)
    ecs = boto3.client("ecs", region_name=config.region)
    agent = Agent(s3, config.bucket, CloudPipeline(s3, ecs, config))
    log("agent_started", port=PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(agent)).serve_forever()


if __name__ == "__main__":
    main()
