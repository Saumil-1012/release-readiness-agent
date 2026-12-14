"""Runner logic without Docker: a fake `subprocess.run` records commands and writes junit files.

Covers failure modes 4 (flaky), 6 (isolation flags), 9 (not verified).
"""

import subprocess
from pathlib import Path

import pytest

from rra import runner as R

JUNIT = """<?xml version="1.0"?><testsuites><testsuite name="pytest">{cases}</testsuite></testsuites>"""


def case(name, kind=None, message=""):
    if kind is None:
        return f'<testcase classname="t" name="{name}" time="0.1"/>'
    return f'<testcase classname="t" name="{name}" time="0.1"><{kind} message="{message}">trace</{kind}></testcase>'


class FakeDocker:
    """Pretends to be the docker CLI. `attempts` is a list of junit bodies, one per attempt
    (None = runner produced no junit.xml)."""

    def __init__(self, attempts):
        self.attempts = list(attempts)
        self.commands = []

    def __call__(self, cmd, **kwargs):
        self.commands.append(cmd)
        if cmd[1] == "run" and "--rm" in cmd:  # the runner container
            body = self.attempts.pop(0)
            out = Path(cmd[cmd.index("-v", cmd.index("-v") + 1) + 1].split(":")[0])
            if body is not None:
                (out / "junit.xml").write_text(JUNIT.format(cases=body))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


def run_req(tmp_path, attempts):
    test_file = tmp_path / "test_req_001.py"
    test_file.write_text("def test_a(kuksa): pass\n")
    fake = FakeDocker(attempts)
    result = R.DockerRunner(docker="docker", run=fake).run_requirement("REQ-001", test_file, tmp_path / "evidence")
    return result, fake


# ---- classification rules

@pytest.mark.parametrize("outcomes, expected", [
    (["passed"], "passed"),
    (["failed", "failed", "failed"], "failed"),
    (["failed", "passed"], "flaky"),
    (["not_verified", "passed"], "flaky"),
    (["not_verified"] * 3, "not_verified"),
    (["not_verified", "failed", "not_verified"], "failed"),
])
def test_classify(outcomes, expected):
    assert R.classify(outcomes) == expected


def test_requirement_is_as_good_as_its_worst_test():
    assert R.worst(["passed", "flaky"]) == "flaky"
    assert R.worst(["passed", "failed", "flaky"]) == "failed"
    assert R.worst([]) == "not_verified"


# ---- junit parsing

def test_parse_junit_outcomes():
    xml = JUNIT.format(cases=case("ok") + case("bad", "failure", "assert 1 == 2")
                       + case("down", "error", "rra.kuksa_api.KuksaUnavailable: connection refused")
                       + case("skip", "skipped"))
    r = R.parse_junit(xml)
    assert {k: v["outcome"] for k, v in r.items()} == {
        "ok": "passed", "bad": "failed", "down": "not_verified", "skip": "failed"}


# ---- reruns and flaky detection (failure mode 4)

def test_pass_first_time_runs_once(tmp_path):
    result, _ = run_req(tmp_path, [case("test_a")])
    assert (result.result, result.attempts) == ("passed", 1)


def test_fail_then_pass_is_flaky_not_passed(tmp_path):
    result, _ = run_req(tmp_path, [case("test_a", "failure", "x"), case("test_a")])
    assert (result.result, result.attempts) == ("flaky", 2)


def test_always_failing_is_retried_max_three_times(tmp_path):
    result, _ = run_req(tmp_path, [case("test_a", "failure", "x")] * 3)
    assert (result.result, result.attempts) == ("failed", 3)


# ---- broker or runner down (failure mode 9)

def test_broker_unreachable_is_not_verified(tmp_path):
    down = case("test_a", "error", "KuksaUnavailable: refused")
    result, _ = run_req(tmp_path, [down] * 3)
    assert result.result == "not_verified"


def test_no_junit_at_all_is_not_verified(tmp_path):
    result, _ = run_req(tmp_path, [None, None, None])
    assert result.result == "not_verified"


# ---- isolation (failure mode 6)

def test_runner_container_is_locked_down(tmp_path):
    _, fake = run_req(tmp_path, [case("test_a")])
    network_cmd = next(c for c in fake.commands if c[1:3] == ["network", "create"])
    assert "--internal" in network_cmd  # no internet on the test network
    runner = next(c for c in fake.commands if c[1] == "run" and "--rm" in c)
    for flag in ["--read-only", "--cap-drop", "ALL", "no-new-privileges", "--memory",
                 "--pids-limit", "--cpus", "--user"]:
        assert flag in runner, flag
    envs = [runner[i + 1] for i, x in enumerate(runner) if x == "-e"]
    assert all(e.split("=")[0] in {"RRA_KUKSA_HOST", "RRA_TEST_TIMEOUT_S"} for e in envs)
    test_mount = next(runner[i + 1] for i, x in enumerate(runner) if x == "-v" and "test_req" in runner[i + 1])
    assert test_mount.endswith(":ro")  # tests cannot change their own file


def test_fresh_broker_per_attempt_and_always_cleaned_up(tmp_path):
    _, fake = run_req(tmp_path, [case("test_a", "failure", "x"), case("test_a")])
    brokers = [c for c in fake.commands if c[1] == "run" and "-d" in c]
    removed = [c for c in fake.commands if c[1:3] == ["rm", "-f"]]
    nets_removed = [c for c in fake.commands if c[1:3] == ["network", "rm"]]
    assert len(brokers) == len(removed) == len(nets_removed) == 2
    assert brokers[0][brokers[0].index("--name") + 1] != brokers[1][brokers[1].index("--name") + 1]


def test_runner_timeout_kills_container_and_fails(tmp_path):
    test_file = tmp_path / "test_req_001.py"
    test_file.write_text("")
    commands = []

    def hanging(cmd, **kwargs):
        commands.append(cmd)
        if cmd[1] == "run" and "--rm" in cmd:
            raise subprocess.TimeoutExpired(cmd, 120)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    result = R.DockerRunner(docker="docker", run=hanging).run_requirement("REQ-001", test_file, tmp_path)
    assert result.result == "failed"
    assert any(c[1] == "kill" for c in commands)
    assert any(c[1:3] == ["rm", "-f"] for c in commands)


# ---- fault injection runs

def test_fault_is_passed_as_the_only_extra_setting(tmp_path):
    cmd = R.runner_cmd("docker", "r", "net", tmp_path / "test_req_001.py", tmp_path, fault="lost_write")
    envs = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-e"]
    assert "RRA_FAULT=lost_write" in envs
    assert {e.split("=")[0] for e in envs} == {"RRA_KUKSA_HOST", "RRA_TEST_TIMEOUT_S", "RRA_FAULT"}


@pytest.mark.parametrize("outcomes, expected", [
    (["passed", "failed"], "caught"),
    (["passed", "passed"], "missed"),
    (["not_verified"], "not_verified"),
    ([], "not_verified"),
])
def test_fault_outcome(outcomes, expected):
    results = {f"t{i}": {"outcome": o} for i, o in enumerate(outcomes)}
    assert R.fault_outcome(results) == expected
