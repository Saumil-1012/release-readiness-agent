"""Phase 4: the test worker. Runs ONE requirement's tests without Docker.

In the cloud there is no Docker daemon to start containers from (Fargate tasks cannot run
Docker), so the worker container holds both the official KUKSA Databroker binary and pytest.
Isolation per attempt now comes from processes instead of containers:

    attempt 1..3:
        start a FRESH databroker process on 127.0.0.1 and a free port
        run pytest in a child process with a minimal environment (no AWS settings, no keys)
        save junit.xml, pytest output and broker output as evidence
        stop the broker

The retry and classification rules are the same functions the Docker runner uses
(rra.runner.run_with_retries / fault_row), so local and cloud results mean the same thing.

Input  (a folder, or a .tar.gz fetched from a pre-signed S3 URL):
    job.json      {"requirement_id": ..., "test_file": "test_req_001.py", "faults": [...]}
    <test file>
Output (a folder, or a .tar.gz uploaded to a pre-signed S3 URL):
    result.json   {"run": <RequirementRun>, "faults": {fault: {...}} or null}
    evidence/...  junit.xml, pytest.log, broker.log per attempt and per fault

The worker never receives AWS credentials. In the cloud it gets two pre-signed URLs (one to
read its input, one to write its output) and the ECS task has no task role at all, so a
generated test that misbehaves has nothing to steal (failure mode 6).
"""

import argparse
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from dataclasses import asdict
from pathlib import Path

from rra.runner import PASSED, TEST_TIMEOUT_S, fault_row, parse_junit, run_with_retries

BROKER_BIN = os.environ.get("RRA_BROKER_BIN", "/app/databroker")
VSS_FILE = os.environ.get("RRA_VSS_FILE", "/app/vss_release_6.0.json")
CONFTEST = os.environ.get("RRA_CONFTEST", "/app/conftest.py")
BROKER_START_S = 10       # wait for the broker port to open
PYTEST_TIMEOUT_S = 120    # whole pytest process, per attempt
MAX_DOWNLOAD_BYTES = 5_000_000


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_port(port: int, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


def broker_cmd(port: int) -> list[str]:
    return [BROKER_BIN, "--address", "127.0.0.1", "--port", str(port),
            "--vss", VSS_FILE, "--insecure"]


def pytest_env(port: int, fault: str, home: str) -> dict[str, str]:
    """The ONLY environment the generated tests get. Nothing is inherited from the worker."""
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH": os.environ.get("RRA_TEST_PYTHONPATH", "/app"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": home,
        "RRA_KUKSA_HOST": "127.0.0.1",
        "RRA_KUKSA_PORT": str(port),
        "RRA_TEST_TIMEOUT_S": str(TEST_TIMEOUT_S),
    }
    if fault:
        env["RRA_FAULT"] = fault
    return env


class ProcessRunner:
    """Same `run_attempt` contract as DockerRunner, with processes instead of containers."""

    def __init__(self, popen=subprocess.Popen, run=subprocess.run):
        self._popen = popen  # injectable, so unit tests need no broker binary
        self._run = run

    def run_attempt(self, test_file: Path, out_dir: Path, fault: str = "") -> dict[str, dict]:
        out_dir.mkdir(parents=True, exist_ok=True)
        port = free_port()
        broker_log = open(out_dir / "broker.log", "w")
        try:
            broker = self._popen(broker_cmd(port), stdout=broker_log, stderr=subprocess.STDOUT,
                                 env={"PATH": "/usr/bin:/bin"})
        except OSError as exc:  # binary missing or not executable
            broker_log.close()
            (out_dir / "pytest.log").write_text(f"broker could not start: {exc}; tests not run")
            return {}  # -> not_verified, never passed
        try:
            if not wait_for_port(port, BROKER_START_S):
                (out_dir / "pytest.log").write_text("broker did not open its port; tests not run")
                return {}  # -> not_verified, never passed
            with tempfile.TemporaryDirectory() as work:
                # A fresh folder per attempt: the test file and our conftest, nothing else.
                shutil.copy(test_file, Path(work) / test_file.name)
                shutil.copy(CONFTEST, Path(work) / "conftest.py")
                cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                       work, f"--junitxml={out_dir.resolve() / 'junit.xml'}"]
                try:
                    proc = self._run(cmd, cwd=work, env=pytest_env(port, fault, work),
                                     capture_output=True, text=True, timeout=PYTEST_TIMEOUT_S)
                    (out_dir / "pytest.log").write_text(proc.stdout + proc.stderr)
                except subprocess.TimeoutExpired:
                    msg = f"pytest killed after {PYTEST_TIMEOUT_S} s"
                    (out_dir / "pytest.log").write_text(msg)
                    return {"<whole file>": {"outcome": "failed", "seconds": PYTEST_TIMEOUT_S,
                                             "message": msg}}
        finally:
            broker.terminate()
            try:
                broker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                broker.kill()
            broker_log.close()

        junit = out_dir / "junit.xml"
        if not junit.exists():
            return {}
        return parse_junit(junit.read_text())


def run_job(in_dir: Path, out_dir: Path, runner: ProcessRunner | None = None) -> dict:
    """Run one requirement (and its fault row, if it passed). Writes out_dir/result.json."""
    runner = runner or ProcessRunner()
    job = json.loads((in_dir / "job.json").read_text())
    test_file = in_dir / Path(job["test_file"]).name   # never a path outside the input folder
    evidence = out_dir / "evidence" / job["requirement_id"]
    run = run_with_retries(runner.run_attempt, job["requirement_id"], test_file, evidence)
    faults = None
    if run.result == PASSED and job.get("faults"):
        faults = fault_row(runner.run_attempt, test_file, evidence, job["faults"])
    run.test_file = job["test_file"]
    run.evidence_dir = f"evidence/{job['requirement_id']}"
    result = {"run": asdict(run), "faults": faults}
    (out_dir / "result.json").write_text(json.dumps(result, indent=2))
    return result


# ---------------------------------------------------------------- cloud transport (pre-signed URLs)

def download_tar(url: str, dest: Path) -> None:
    with urllib.request.urlopen(url, timeout=30) as resp:
        data = resp.read(MAX_DOWNLOAD_BYTES + 1)
    if len(data) > MAX_DOWNLOAD_BYTES:
        raise ValueError("input bundle is too large")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        tar.extractall(dest, filter="data")   # "data" refuses absolute paths and ../ tricks


def upload_tar(src: Path, url: str) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        tar.add(src, arcname=".")
    req = urllib.request.Request(url, data=buf.getvalue(), method="PUT",
                                 headers={"Content-Type": "application/gzip"})
    with urllib.request.urlopen(req, timeout=30):
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one requirement's tests on a fresh broker.")
    parser.add_argument("--in", dest="in_dir", help="local input folder")
    parser.add_argument("--out", dest="out_dir", help="local output folder")
    args = parser.parse_args(argv)

    start = time.monotonic()
    if args.in_dir:  # local mode: folders mounted into the container
        result = run_job(Path(args.in_dir), Path(args.out_dir))
    else:            # cloud mode: pre-signed URLs come from the task's environment
        in_url, out_url = os.environ.pop("RRA_INPUT_URL"), os.environ.pop("RRA_OUTPUT_URL")
        with tempfile.TemporaryDirectory() as tmp:
            in_dir, out_dir = Path(tmp) / "in", Path(tmp) / "out"
            in_dir.mkdir()
            out_dir.mkdir()
            download_tar(in_url, in_dir)
            result = run_job(in_dir, out_dir)
            upload_tar(out_dir, out_url)
    # One structured log line per job; CloudWatch keeps it (see infra/).
    print(json.dumps({"event": "worker_done", "requirement_id": result["run"]["requirement_id"],
                      "result": result["run"]["result"], "attempts": result["run"]["attempts"],
                      "faults_run": len(result["faults"] or {}),
                      "seconds": round(time.monotonic() - start, 2)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
