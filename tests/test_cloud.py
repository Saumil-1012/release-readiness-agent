"""Phase 4 cloud parts with fake AWS clients: no AWS account, no network, no cost."""

import io
import json
import tarfile
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from rra import agent_app, cloud, costs
from rra.runner import NOT_VERIFIED, PASSED

CONFIG = cloud.CloudConfig(region="eu-north-1", bucket="bkt", cluster="c", task_definition="td",
                           container_name="worker", subnets=["subnet-1"],
                           security_groups=["sg-1"], worker_image="img@sha256:1")


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.presigned: list[tuple] = []

    def upload_file(self, path, bucket, key):
        self.objects[key] = Path(path).read_bytes()

    def download_file(self, bucket, key, path):
        if key not in self.objects:
            raise FileNotFoundError(key)
        Path(path).write_bytes(self.objects[key])

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.presigned.append((op, Params, ExpiresIn))
        return f"https://bkt.s3.eu-north-1.amazonaws.com/{Params['Key']}?sig"

    def put_object(self, Bucket, Key, Body, ContentType=""):
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}


def worker_output(req_id: str, result: str = PASSED) -> bytes:
    """What a worker task uploads: result.json + evidence, as .tar.gz."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        body = json.dumps({"run": {"requirement_id": req_id, "test_file": "x.py", "result": result,
                                   "attempts": 1, "tests": [], "seconds": 1.0,
                                   "evidence_dir": f"evidence/{req_id}", "note": ""},
                           "faults": {"lost_write": {"outcome": "caught", "failing_tests": []}}})
        for name, data in (("result.json", body.encode()),
                           (f"evidence/{req_id}/attempt-1/junit.xml", b"<testsuites/>")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeEcs:
    """Starts tasks; each 'runs' by putting its output into FakeS3 (unless told to crash)."""

    def __init__(self, s3, crash=(), refuse=()):
        self.s3, self.crash, self.refuse = s3, set(crash), set(refuse)
        self.calls = []
        self.tasks = {}

    def run_task(self, **kw):
        self.calls.append(kw)
        req = next(t["value"] for t in kw["tags"] if t["key"] == "requirement")
        if req in self.refuse:
            return {"tasks": [], "failures": [{"reason": "RESOURCE:CPU"}]}
        arn = f"arn:task/{req}"
        start = datetime(2026, 12, 14, tzinfo=timezone.utc)
        self.tasks[arn] = {"taskArn": arn, "lastStatus": "STOPPED", "pullStartedAt": start,
                           "stoppedAt": start + timedelta(seconds=90),
                           "stopCode": "EssentialContainerExited",
                           "containers": [{"exitCode": 1 if req in self.crash else 0}]}
        if req not in self.crash:
            self.s3.objects[f"runs/r1/jobs/{req}/out.tar.gz"] = worker_output(req)
        return {"tasks": [{"taskArn": arn}]}

    def describe_tasks(self, cluster, tasks):
        return {"tasks": [self.tasks[a] for a in tasks]}

    def stop_task(self, **kw):
        pass


def make_run(tmp_path, reqs=("REQ-001", "REQ-002")):
    run = tmp_path / "run"
    (run / "tests").mkdir(parents=True)
    results = []
    for r in reqs:
        name = f"tests/test_{r.lower().replace('-', '_')}.py"
        (run / name).write_text("def test_a(): pass\n")
        results.append({"requirement_id": r, "test_file": name})
    (run / "generation.json").write_text(json.dumps({"results": results}))
    return run


# ---------------------------------------------------------------- ECS executor

def test_tasks_run_private_with_only_two_urls(tmp_path):
    from rra.jobs import run_with_workers
    s3 = FakeS3()
    ecs = FakeEcs(s3)
    executor = cloud.EcsExecutor(CONFIG, "r1", ecs, s3, sleep=lambda s: None)
    run_with_workers(make_run(tmp_path), executor, faults=["lost_write"])

    call = ecs.calls[0]
    net = call["networkConfiguration"]["awsvpcConfiguration"]
    assert net["assignPublicIp"] == "DISABLED" and net["subnets"] == ["subnet-1"]
    env = call["overrides"]["containerOverrides"][0]["environment"]
    assert [e["name"] for e in env] == ["RRA_INPUT_URL", "RRA_OUTPUT_URL"]
    assert len(json.dumps(call["overrides"])) < 8192   # ECS limit for overrides
    ops = sorted(op for op, _, _ in s3.presigned)
    assert ops == ["get_object", "get_object", "put_object", "put_object"]
    assert all(exp <= 3600 for _, _, exp in s3.presigned)


def test_results_are_assembled_in_the_usual_format(tmp_path):
    from rra.jobs import run_with_workers
    s3 = FakeS3()
    run = make_run(tmp_path)
    executor = cloud.EcsExecutor(CONFIG, "r1", FakeEcs(s3), s3, sleep=lambda s: None)
    run_with_workers(run, executor, faults=["lost_write"])
    execution = json.loads((run / "execution.json").read_text())
    assert [r["result"] for r in execution["runs"]] == [PASSED, PASSED]
    assert (run / "evidence/REQ-001/attempt-1/junit.xml").exists()
    assert json.loads((run / "faults.json").read_text())["matrix"]["REQ-002"]
    assert [t["seconds"] for t in executor.task_log] == [90.0, 90.0]


def test_crashed_or_refused_task_is_not_verified(tmp_path):
    from rra.jobs import run_with_workers
    s3 = FakeS3()
    run = make_run(tmp_path, ("REQ-001", "REQ-002", "REQ-003"))
    ecs = FakeEcs(s3, crash={"REQ-002"}, refuse={"REQ-003"})
    run_with_workers(run, cloud.EcsExecutor(CONFIG, "r1", ecs, s3, sleep=lambda s: None))
    results = {r["requirement_id"]: r for r in
               json.loads((run / "execution.json").read_text())["runs"]}
    assert results["REQ-001"]["result"] == PASSED
    assert results["REQ-002"]["result"] == NOT_VERIFIED
    assert results["REQ-003"]["result"] == NOT_VERIFIED
    assert "did not start" in results["REQ-003"]["note"]


def test_tasks_still_running_at_the_limit_are_stopped(monkeypatch):
    stopped = []

    class Slow:
        def describe_tasks(self, cluster, tasks):
            return {"tasks": [{"taskArn": a, "lastStatus": "RUNNING"} for a in tasks]}

        def stop_task(self, cluster, task, reason):
            stopped.append(task)

    monkeypatch.setattr(cloud, "WAIT_LIMIT_S", -1)
    done = cloud.EcsExecutor(CONFIG, "r1", Slow(), FakeS3(), sleep=lambda s: None).wait(["a"])
    assert done == {} and stopped == ["a"]


def test_download_never_writes_outside_destination(tmp_path):
    class Lister(FakeS3):
        def get_paginator(self, name):
            objs = self.objects

            class P:
                def paginate(self, Bucket, Prefix):
                    return [{"Contents": [{"Key": k} for k in objs if k.startswith(Prefix)]}]
            return P()

    s3 = Lister()
    s3.objects = {"runs/r1/result/report.md": b"ok", "runs/r1/result/../../evil": b"x"}
    count = cloud.download_run(s3, "bkt", "r1", tmp_path / "dest")
    assert count == 1 and (tmp_path / "dest/report.md").read_bytes() == b"ok"
    assert not (tmp_path / "evil").exists()


# ---------------------------------------------------------------- cost

def test_fargate_cost_uses_one_minute_minimum():
    assert costs.fargate_usd([10], 1, 2) == pytest.approx(
        60 / 3600 * (costs.FARGATE_VCPU_HOUR + 2 * costs.FARGATE_GB_HOUR))


def test_run_cost_adds_all_parts():
    c = costs.run_cost({"cost_usd": 0.01}, [{"seconds": 120}], 3600, (1, 2), (2, 8))
    expected = 0.01 + costs.fargate_usd([120], 1, 2) + costs.agentcore_upper_bound_usd(3600, 2, 8)
    assert c["total_usd_estimate"] == pytest.approx(expected, abs=1e-5)
    assert "VPC endpoint" in c["not_included"]


# ---------------------------------------------------------------- agent service

class FakePipeline:
    def __init__(self, fail_at=None):
        self.fail_at = fail_at
        self.release = threading.Event()

    def generate(self, split, run_dir):
        self.release.wait(5)
        if self.fail_at == "generate":
            raise RuntimeError("model unavailable")

    def execute(self, run_id, run_dir):
        return []

    def finish(self, run_id, run_dir, tasks, seconds):
        return {"recommendation": "READY FOR HUMAN REVIEW", "counts": {}}


def test_ping_is_busy_while_a_run_is_in_progress():
    s3, pipe = FakeS3(), FakePipeline()
    agent = agent_app.Agent(s3, "bkt", pipe)
    assert agent.ping()["status"] == "Healthy"
    run_id = agent.start("dev")["run_id"]
    assert agent.ping()["status"] == "HealthyBusy"
    assert "error" in agent.start("dev")                  # one run per session
    pipe.release.set()
    agent._thread.join(5)
    assert agent.ping()["status"] == "Healthy"
    status = agent.get_status(run_id)
    assert status["stage"] == "done" and "human decision" in status["note"]


def test_failed_run_is_reported_as_failed_not_passed():
    s3, pipe = FakeS3(), FakePipeline(fail_at="generate")
    agent = agent_app.Agent(s3, "bkt", pipe)
    run_id = agent.start("dev")["run_id"]
    pipe.release.set()
    agent._thread.join(5)
    status = agent.get_status(run_id)
    assert status["stage"] == "failed" and status["failed_during"] == "generating"
    assert "must not be released" in status["note"]


def test_agent_has_no_approve_action_and_checks_input():
    agent = agent_app.Agent(FakeS3(), "bkt", FakePipeline())
    assert "error" in agent.invoke({"action": "approve", "run_id": "x"})
    assert "error" in agent.invoke({"action": "start", "split": "prod"})
    assert agent.invoke({"action": "status", "run_id": "../../etc"}) == {"error": "invalid run_id"}


def test_http_contract_ping_and_invocations():
    pipe = FakePipeline()
    agent = agent_app.Agent(FakeS3(), "bkt", pipe)
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent_app.make_handler(agent))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/ping") as r:
            assert json.loads(r.read())["status"] == "Healthy"
        req = urllib.request.Request(base + "/invocations", method="POST",
                                     data=json.dumps({"action": "start"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            assert json.loads(r.read())["status"] == "started"
        bad = urllib.request.Request(base + "/invocations", method="POST", data=b"[1, 2]")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad)
        assert err.value.code == 400
    finally:
        pipe.release.set()
        agent._thread.join(5)
        server.shutdown()
