"""Phase 2: run generated tests against a real KUKSA Databroker, isolated in Docker.

For every requirement that has a test file:

    attempt 1..3:
        create a private Docker network with NO internet (--internal)
        start a FRESH broker on it (so no test sees another test's data)
        run pytest in a locked-down runner container on the same network
        save junit.xml, pytest output and broker logs as evidence
        remove the broker and the network
        stop if every test passed

Result per test, over all attempts (failure modes 4 and 9):
    passed        first attempt passed
    flaky         failed or errored at least once, passed at least once  -> never counted as passed
    failed        never passed, and failed at least once
    not_verified  the broker could not be reached in any attempt         -> never counted as passed

Fault matrix (run_faults): every requirement whose tests PASSED on a clean broker is run once
more per fault in rra.faults. "caught" means at least one test failed under the fault.
The runner does not know which faults matter for which requirement; only evaluation does.
"""

import json
import shutil
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path

BROKER_IMAGE = "ghcr.io/eclipse-kuksa/kuksa-databroker:0.7.2"
RUNNER_IMAGE = "rra-runner:dev"
MAX_ATTEMPTS = 3              # 1 run + up to 2 reruns
RUNNER_TIMEOUT_S = 120        # whole pytest container, per attempt
TEST_TIMEOUT_S = 20           # per test, enforced inside the container

PASSED, FAILED, FLAKY, NOT_VERIFIED = "passed", "failed", "flaky", "not_verified"


def find_docker() -> str:
    for candidate in (shutil.which("docker"), str(Path.home() / ".docker/bin/docker")):
        if candidate and Path(candidate).exists():
            return candidate
    raise FileNotFoundError("docker command not found")


# ---------------------------------------------------------------- docker commands

def network_create_cmd(docker: str, network: str) -> list[str]:
    # --internal: containers on this network cannot reach the internet.
    return [docker, "network", "create", "--internal", network]


def broker_cmd(docker: str, name: str, network: str) -> list[str]:
    return [docker, "run", "-d", "--name", name, "--network", network,
            "--network-alias", "kuksa", BROKER_IMAGE, "--insecure"]


def runner_cmd(docker: str, name: str, network: str, test_file: Path, out_dir: Path,
               fault: str = "") -> list[str]:
    """The locked-down container that executes generated code (failure mode 6)."""
    fault_env = ["-e", f"RRA_FAULT={fault}"] if fault else []
    return [
        docker, "run", "--rm", "--name", name,
        "--network", network,                     # only the private, internet-less network
        "--read-only", "--tmpfs", "/tmp:size=16m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", "512m", "--cpus", "1", "--pids-limit", "128",
        "--user", "1000:1000",
        # The ONLY environment variables the tests get. No keys, no AWS settings.
        "-e", "RRA_KUKSA_HOST=kuksa", "-e", f"RRA_TEST_TIMEOUT_S={TEST_TIMEOUT_S}", *fault_env,
        "-v", f"{test_file.resolve()}:/work/tests/{test_file.name}:ro",
        "-v", f"{out_dir.resolve()}:/work/out",
        RUNNER_IMAGE,
        "/work/tests", "--junitxml=/work/out/junit.xml",
    ]


# ---------------------------------------------------------------- junit parsing

def parse_junit(xml_text: str) -> dict[str, dict]:
    """junit.xml -> {test name: {"outcome": ..., "message": ..., "seconds": ...}}."""
    results = {}
    root = ET.fromstring(xml_text)
    for case in root.iter("testcase"):
        name = case.get("name", "?")
        seconds = float(case.get("time", 0) or 0)
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        skipped = case.find("skipped")
        if problem is not None:
            text = (problem.get("message") or "") + "\n" + (problem.text or "")
            outcome = NOT_VERIFIED if "KuksaUnavailable" in text else FAILED
            message = (problem.get("message") or "").strip()[:300]
        elif skipped is not None:
            outcome, message = FAILED, "test was skipped (skips are not allowed)"
        else:
            outcome, message = PASSED, ""
        results[name] = {"outcome": outcome, "message": message, "seconds": seconds}
    return results


# ---------------------------------------------------------------- classification

def classify(outcomes: list[str]) -> str:
    """One test's outcomes over its attempts -> final result."""
    if outcomes and outcomes[0] == PASSED:
        return PASSED
    if outcomes and all(o == NOT_VERIFIED for o in outcomes):
        return NOT_VERIFIED
    if PASSED in outcomes:
        return FLAKY
    return FAILED


SEVERITY = [FAILED, FLAKY, NOT_VERIFIED, PASSED]  # worst first


def worst(results: list[str]) -> str:
    """A requirement is only as good as its worst test."""
    if not results:
        return NOT_VERIFIED
    return min(results, key=SEVERITY.index)


@dataclass
class TestResult:
    name: str
    result: str
    outcomes: list[str]
    last_message: str = ""


@dataclass
class RequirementRun:
    requirement_id: str
    test_file: str
    result: str
    attempts: int
    tests: list[TestResult] = field(default_factory=list)
    evidence_dir: str = ""
    seconds: float = 0.0
    note: str = ""


# ---------------------------------------------------------------- running

class DockerRunner:
    def __init__(self, docker: str | None = None, run=subprocess.run):
        self.docker = docker or find_docker()
        self._run = run  # injectable, so unit tests need no Docker

    def sh(self, cmd: list[str], timeout: float = 60, check: bool = False):
        return self._run(cmd, capture_output=True, text=True, timeout=timeout, check=check)

    def run_attempt(self, test_file: Path, out_dir: Path, fault: str = "") -> dict[str, dict]:
        """One attempt with a fresh broker. Returns parsed junit results ({} if none)."""
        out_dir.mkdir(parents=True, exist_ok=True)
        tag = uuid.uuid4().hex[:8]
        network, broker, runner = f"rra-net-{tag}", f"rra-broker-{tag}", f"rra-runner-{tag}"
        try:
            self.sh(network_create_cmd(self.docker, network), check=True)
            self.sh(broker_cmd(self.docker, broker, network), check=True)
            try:
                proc = self.sh(runner_cmd(self.docker, runner, network, test_file, out_dir, fault),
                               timeout=RUNNER_TIMEOUT_S)
                (out_dir / "pytest.log").write_text(proc.stdout + proc.stderr)
            except subprocess.TimeoutExpired:
                self.sh([self.docker, "kill", runner])
                (out_dir / "pytest.log").write_text(f"runner killed after {RUNNER_TIMEOUT_S} s")
                return {"<whole file>": {"outcome": FAILED, "seconds": RUNNER_TIMEOUT_S,
                                         "message": f"runner killed after {RUNNER_TIMEOUT_S} s"}}
            logs = self.sh([self.docker, "logs", broker])
            (out_dir / "broker.log").write_text(logs.stdout + logs.stderr)
        finally:
            self.sh([self.docker, "rm", "-f", broker])
            self.sh([self.docker, "network", "rm", network])

        junit = out_dir / "junit.xml"
        if not junit.exists():
            return {}
        return parse_junit(junit.read_text())

    def run_requirement(self, requirement_id: str, test_file: Path, evidence_root: Path) -> RequirementRun:
        return run_with_retries(self.run_attempt, requirement_id, test_file, evidence_root / requirement_id)


# ---------------------------------------------------------------- shared by every executor

def run_with_retries(run_attempt, requirement_id: str, test_file: Path, evidence: Path) -> RequirementRun:
    """Run up to MAX_ATTEMPTS times until every test passes, then classify each test.

    `run_attempt(test_file, out_dir, fault="")` runs one attempt on a fresh broker and returns
    parsed junit results. The Docker runner and the test worker pass their own version.
    """
    start = time.monotonic()
    history: dict[str, list[str]] = {}
    messages: dict[str, str] = {}
    attempts = 0
    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempts = attempt
        results = run_attempt(test_file, evidence / f"attempt-{attempt}")
        if not results:
            results = {"<whole file>": {"outcome": NOT_VERIFIED, "seconds": 0,
                                        "message": "no junit.xml produced (runner did not start?)"}}
        for name, r in results.items():
            history.setdefault(name, []).append(r["outcome"])
            if r["message"]:
                messages[name] = r["message"]
        if all(r["outcome"] == PASSED for r in results.values()):
            break

    tests = [TestResult(n, classify(o), o, messages.get(n, "")) for n, o in history.items()]
    return RequirementRun(
        requirement_id=requirement_id,
        test_file=str(test_file),
        result=worst([t.result for t in tests]),
        attempts=attempts,
        tests=tests,
        evidence_dir=str(evidence),
        seconds=round(time.monotonic() - start, 2),
    )


def fault_row(run_attempt, test_file: Path, evidence: Path, faults: list[str]) -> dict[str, dict]:
    """Run a passing test once under each fault -> {fault: {"outcome", "failing_tests"}}."""
    row = {}
    for fault in faults:
        results = run_attempt(test_file, evidence / f"fault-{fault}", fault)
        failing = [n for n, r in results.items() if r["outcome"] == FAILED]
        row[fault] = {"outcome": fault_outcome(results), "failing_tests": failing}
    return row


def run_all(run_dir: Path, runner: DockerRunner) -> dict:
    """Run every generated test in a generation run folder. Writes execution.json."""
    run_dir = Path(run_dir)
    generation = json.loads((run_dir / "generation.json").read_text())
    start = time.monotonic()
    runs = []
    for item in generation["results"]:
        if not item.get("test_file"):
            continue
        runs.append(runner.run_requirement(item["requirement_id"], run_dir / item["test_file"],
                                           run_dir / "evidence"))
    execution = {
        "broker_image": BROKER_IMAGE,
        "broker_image_digest": _image_digest(runner, BROKER_IMAGE),
        "runner_image": RUNNER_IMAGE,
        "runner_image_id": _image_id(runner, RUNNER_IMAGE),
        "max_attempts": MAX_ATTEMPTS,
        "test_timeout_s": TEST_TIMEOUT_S,
        "seconds": round(time.monotonic() - start, 2),
        "runs": [asdict(r) for r in runs],
    }
    (run_dir / "execution.json").write_text(json.dumps(execution, indent=2))
    return execution


CAUGHT, MISSED = "caught", "missed"


def fault_outcome(results: dict[str, dict]) -> str:
    """One run under a fault -> caught / missed / not_verified."""
    outcomes = [r["outcome"] for r in results.values()]
    if not outcomes or all(o == NOT_VERIFIED for o in outcomes):
        return NOT_VERIFIED
    if any(o == FAILED for o in outcomes):
        return CAUGHT
    return MISSED


def run_faults(run_dir: Path, runner: DockerRunner, faults: list[str] | None = None) -> dict:
    """Run every passing test once under every fault. Writes faults.json."""
    from rra.faults import FAULTS

    run_dir = Path(run_dir)
    execution = json.loads((run_dir / "execution.json").read_text())
    faults = faults or list(FAULTS)
    start = time.monotonic()
    matrix: dict[str, dict[str, dict]] = {}
    for item in execution["runs"]:
        if item["result"] != PASSED:
            continue  # a test that fails on a correct broker says nothing about faults
        req_id = item["requirement_id"]
        matrix[req_id] = fault_row(runner.run_attempt, Path(item["test_file"]),
                                   run_dir / "evidence" / req_id, faults)
    summary = {
        "faults": faults,
        "seconds": round(time.monotonic() - start, 2),
        "matrix": matrix,
    }
    (run_dir / "faults.json").write_text(json.dumps(summary, indent=2))
    return summary


def _image_digest(runner: DockerRunner, image: str) -> str:
    proc = runner.sh([runner.docker, "inspect", "--format", "{{index .RepoDigests 0}}", image])
    return proc.stdout.strip()


def _image_id(runner: DockerRunner, image: str) -> str:
    proc = runner.sh([runner.docker, "inspect", "--format", "{{.Id}}", image])
    return proc.stdout.strip()
