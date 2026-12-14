"""Phase 4 worker and job splitting. No Docker, no broker binary, no AWS needed."""

import io
import json
import subprocess
import tarfile

import pytest

from rra import jobs, worker
from rra.runner import FAILED, NOT_VERIFIED, PASSED

JUNIT_PASS = """<testsuites><testsuite><testcase name="test_a" time="0.1"/></testsuite></testsuites>"""
JUNIT_FAIL = """<testsuites><testsuite><testcase name="test_a" time="0.1">
<failure message="assert 1 == 2">x</failure></testcase></testsuite></testsuites>"""


# ---------------------------------------------------------------- worker environment

def test_tests_get_no_aws_settings_or_keys(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "secret")
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/creds")
    monkeypatch.setenv("RRA_OUTPUT_URL", "https://example/put")
    env = worker.pytest_env(5555, "", "/tmp/x")
    assert not [k for k in env if k.startswith("AWS") or "URL" in k or "KEY" in k]
    assert env["RRA_KUKSA_HOST"] == "127.0.0.1" and env["RRA_KUKSA_PORT"] == "5555"
    assert "RRA_FAULT" not in env


def test_fault_is_passed_only_when_set():
    assert worker.pytest_env(1, "lost_write", "/tmp")["RRA_FAULT"] == "lost_write"


def test_broker_listens_on_localhost_only():
    cmd = worker.broker_cmd(4242)
    assert cmd[cmd.index("--address") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--port") + 1] == "4242"


def test_missing_broker_binary_means_no_results(tmp_path, monkeypatch):
    """No broker -> {} -> not_verified, never passed (failure mode 9)."""
    def no_binary(*a, **k):
        raise FileNotFoundError("no databroker")
    runner = worker.ProcessRunner(popen=no_binary)
    test = tmp_path / "test_x.py"
    test.write_text("def test_a(): pass\n")
    assert runner.run_attempt(test, tmp_path / "out") == {}
    assert "could not start" in (tmp_path / "out" / "pytest.log").read_text()


# ---------------------------------------------------------------- run_job

class FakeRunner:
    """Answers each attempt from a list of junit texts; records the faults asked for."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def run_attempt(self, test_file, out_dir, fault=""):
        self.calls.append(fault)
        out_dir.mkdir(parents=True, exist_ok=True)
        from rra.runner import parse_junit
        return parse_junit(self.answers.pop(0)) if self.answers else {}


def make_input(tmp_path, faults):
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    (in_dir / "test_req_001.py").write_text("def test_a(): pass\n")
    (in_dir / "job.json").write_text(json.dumps(
        {"requirement_id": "REQ-001", "test_file": "test_req_001.py", "faults": faults}))
    return in_dir


def test_passing_requirement_runs_its_fault_row(tmp_path):
    runner = FakeRunner([JUNIT_PASS, JUNIT_FAIL, JUNIT_PASS])
    out = tmp_path / "out"
    out.mkdir()
    result = worker.run_job(make_input(tmp_path, ["lost_write", "wrong_value"]), out, runner)
    assert result["run"]["result"] == PASSED
    assert runner.calls == ["", "lost_write", "wrong_value"]
    assert result["faults"]["lost_write"]["outcome"] == "caught"
    assert result["faults"]["wrong_value"]["outcome"] == "missed"
    assert json.loads((out / "result.json").read_text()) == result


def test_failing_requirement_is_retried_and_gets_no_fault_row(tmp_path):
    runner = FakeRunner([JUNIT_FAIL] * 3)
    out = tmp_path / "out"
    out.mkdir()
    result = worker.run_job(make_input(tmp_path, ["lost_write"]), out, runner)
    assert result["run"]["result"] == FAILED and result["run"]["attempts"] == 3
    assert result["faults"] is None
    assert runner.calls == ["", "", ""]


def test_job_cannot_point_outside_its_input_folder(tmp_path):
    in_dir = make_input(tmp_path, [])
    job = json.loads((in_dir / "job.json").read_text())
    job["test_file"] = "../../etc/passwd/test_req_001.py"
    (in_dir / "job.json").write_text(json.dumps(job))
    seen = []

    class Spy(FakeRunner):
        def run_attempt(self, test_file, out_dir, fault=""):
            seen.append(test_file)
            return super().run_attempt(test_file, out_dir, fault)

    out = tmp_path / "out"
    out.mkdir()
    worker.run_job(in_dir, out, Spy([JUNIT_PASS]))
    assert seen[0] == in_dir / "test_req_001.py"


def test_bundle_with_path_tricks_is_refused(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"x"
        info = tarfile.TarInfo("../escape.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(worker.urllib.request, "urlopen", lambda url, timeout: Resp(buf.getvalue()))
    with pytest.raises(tarfile.TarError):
        worker.download_tar("https://example/in", tmp_path / "in")
    assert not (tmp_path / "escape.txt").exists()


# ---------------------------------------------------------------- jobs: split and assemble

def make_run(tmp_path):
    run = tmp_path / "run"
    (run / "tests").mkdir(parents=True)
    (run / "tests" / "test_req_001.py").write_text("def test_a(): pass\n")
    (run / "generation.json").write_text(json.dumps({"results": [
        {"requirement_id": "REQ-001", "test_file": "tests/test_req_001.py"},
        {"requirement_id": "REQ-004", "test_file": None},
    ]}))
    return run


def test_one_job_per_requirement_with_a_test(tmp_path):
    run = make_run(tmp_path)
    js = jobs.jobs_for_run(run, ["lost_write"])
    assert [j["requirement_id"] for j in js] == ["REQ-001"]
    job_dir = jobs.make_job(run, js[0], tmp_path / "job")
    assert sorted(p.name for p in job_dir.iterdir()) == ["job.json", "test_req_001.py"]
    assert json.loads((job_dir / "job.json").read_text())["test_file"] == "test_req_001.py"


def test_missing_worker_output_is_not_verified(tmp_path):
    job = {"requirement_id": "REQ-001", "test_file": "tests/test_req_001.py"}
    result = jobs.collect_output(tmp_path, tmp_path / "run", job)
    assert result["run"]["result"] == NOT_VERIFIED
    assert "no result.json" in result["run"]["note"]


def test_result_for_another_requirement_is_rejected(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(
        {"run": {"requirement_id": "REQ-999", "result": PASSED}, "faults": None}))
    job = {"requirement_id": "REQ-001", "test_file": "tests/test_req_001.py"}
    assert jobs.collect_output(tmp_path, tmp_path / "run", job)["run"]["result"] == NOT_VERIFIED


def test_assemble_writes_the_phase_2_and_3_formats(tmp_path):
    run = make_run(tmp_path)
    results = [{"run": {"requirement_id": "REQ-001", "test_file": "tests/test_req_001.py",
                        "result": PASSED, "attempts": 1, "tests": [], "seconds": 1.0,
                        "evidence_dir": "evidence/REQ-001", "note": ""},
                "faults": {"lost_write": {"outcome": "caught", "failing_tests": ["test_a"]}}}]
    jobs.assemble(run, results, 2.0, {"type": "test", "image": "img", "image_id": "sha256:1"})
    execution = json.loads((run / "execution.json").read_text())
    faults = json.loads((run / "faults.json").read_text())
    assert execution["runs"][0]["evidence_dir"] == str(run / "evidence/REQ-001")
    assert execution["runs"][0]["test_file"] == str(run / "tests/test_req_001.py")
    assert execution["broker_image_digest"] == jobs.BROKER_DIGEST
    assert execution["runner_image_id"] == "sha256:1"
    assert faults["faults"] == ["lost_write"]
    assert faults["matrix"]["REQ-001"]["lost_write"]["outcome"] == "caught"


def test_local_worker_container_has_no_network_and_no_privileges(tmp_path):
    cmd = jobs.LocalWorkerExecutor(docker="docker").worker_cmd(tmp_path, tmp_path)
    assert cmd[cmd.index("--network") + 1] == "none"
    assert "--read-only" in cmd and "ALL" in cmd and "1000:1000" in cmd
    assert not [c for c in cmd if c.startswith("-e")]  # no environment passed in


def test_worker_timeout_is_not_verified(tmp_path):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("docker", 1)
    run = make_run(tmp_path)
    job = jobs.jobs_for_run(run, [])[0]
    result = jobs.LocalWorkerExecutor(docker="docker", run=slow).run_job(run, job, tmp_path / "w")
    assert result["run"]["result"] == NOT_VERIFIED
