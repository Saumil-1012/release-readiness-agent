"""Phase 4: split a run into one worker job per requirement, and put the results back together.

    run folder ──make_job──► job folder (job.json + test file) ──worker──► result.json + evidence
         ▲                                                                       │
         └──────────────────────────── assemble ◄───────────────────────────────┘

`assemble` writes execution.json and faults.json in exactly the format the Docker runner
writes, so the report, approval and evaluation code do not care where the tests ran.

Two executors run the jobs:
    LocalWorkerExecutor  docker run --network none rra-worker:dev   (this machine)
    rra.cloud.EcsExecutor  one ECS Fargate task per job               (AWS, Phase 4)
"""

import json
import shutil
import subprocess
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rra.runner import BROKER_IMAGE, MAX_ATTEMPTS, NOT_VERIFIED, TEST_TIMEOUT_S, find_docker

WORKER_IMAGE = "rra-worker:dev"
# The broker binary inside the worker image comes from this exact image (docker/worker.Dockerfile).
BROKER_DIGEST = ("ghcr.io/eclipse-kuksa/kuksa-databroker@sha256:"
                 "27a134f15e3caf79156c72434123babb26e9b80bd5423434c85061d074f74658")
JOB_TIMEOUT_S = 900        # one requirement, all attempts and all faults
PARALLEL_JOBS = 4


def jobs_for_run(run_dir: Path, faults: list[str]) -> list[dict]:
    """One job per requirement that has a generated test file."""
    generation = json.loads((Path(run_dir) / "generation.json").read_text())
    return [{"requirement_id": item["requirement_id"], "test_file": item["test_file"],
             "faults": faults}
            for item in generation["results"] if item.get("test_file")]


def make_job(run_dir: Path, job: dict, job_dir: Path) -> Path:
    """Write the worker's input folder: job.json and the one test file it may run."""
    job_dir.mkdir(parents=True, exist_ok=True)
    name = Path(job["test_file"]).name
    shutil.copy(Path(run_dir) / job["test_file"], job_dir / name)
    (job_dir / "job.json").write_text(json.dumps({**job, "test_file": name}, indent=2))
    return job_dir


def bundle(folder: Path, tar_path: Path) -> Path:
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(folder, arcname=".")
    return tar_path


def missing_result(job: dict, why: str) -> dict:
    """A job that produced nothing is 'not verified', never 'passed' (failure mode 9)."""
    return {"run": {"requirement_id": job["requirement_id"], "test_file": job["test_file"],
                    "result": NOT_VERIFIED, "attempts": 0, "tests": [], "evidence_dir": "",
                    "seconds": 0.0, "note": why},
            "faults": None}


def assemble(run_dir: Path, results: list[dict], seconds: float, executor: dict) -> None:
    """Write execution.json and faults.json from the workers' result.json files."""
    run_dir = Path(run_dir)
    runs, matrix, faults = [], {}, []
    for r in results:
        run = dict(r["run"])
        if run["evidence_dir"]:
            run["evidence_dir"] = str(run_dir / run["evidence_dir"])
        run["test_file"] = str(run_dir / run["test_file"]) if run["test_file"] else ""
        runs.append(run)
        if r["faults"]:
            matrix[run["requirement_id"]] = r["faults"]
            faults = faults or list(r["faults"])
    execution = {"broker_image": BROKER_IMAGE, "broker_image_digest": BROKER_DIGEST,
                 "runner_image": executor["image"], "runner_image_id": executor["image_id"],
                 "executor": executor["type"],
                 "max_attempts": MAX_ATTEMPTS, "test_timeout_s": TEST_TIMEOUT_S,
                 "seconds": round(seconds, 2), "runs": runs}
    (run_dir / "execution.json").write_text(json.dumps(execution, indent=2))
    (run_dir / "faults.json").write_text(json.dumps(
        {"faults": faults, "seconds": round(seconds, 2), "matrix": matrix}, indent=2))


def collect_output(out_dir: Path, run_dir: Path, job: dict) -> dict:
    """Read one worker's result.json and copy its evidence into the run folder."""
    result_file = out_dir / "result.json"
    if not result_file.exists():
        return missing_result(job, "worker produced no result.json")
    result = json.loads(result_file.read_text())
    if result["run"]["requirement_id"] != job["requirement_id"]:
        return missing_result(job, "worker returned a result for a different requirement")
    evidence = out_dir / "evidence"
    if evidence.exists():
        shutil.copytree(evidence, Path(run_dir) / "evidence", dirs_exist_ok=True)
    result["run"]["test_file"] = job["test_file"]
    return result


class LocalWorkerExecutor:
    """Runs each job in the worker image with NO network at all (--network none)."""

    def __init__(self, docker: str | None = None, run=subprocess.run):
        self.docker = docker or find_docker()
        self._run = run

    @property
    def info(self) -> dict:
        proc = self._run([self.docker, "inspect", "--format", "{{.Id}}", WORKER_IMAGE],
                         capture_output=True, text=True)
        return {"type": "local docker, --network none", "image": WORKER_IMAGE,
                "image_id": proc.stdout.strip()}

    def worker_cmd(self, in_dir: Path, out_dir: Path) -> list[str]:
        return [
            self.docker, "run", "--rm",
            "--network", "none",                       # broker is on 127.0.0.1 inside
            "--read-only", "--tmpfs", "/scratch:size=64m,uid=1000",   # same layout as in ECS
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", "1g", "--cpus", "1", "--pids-limit", "256",
            "--user", "1000:1000",
            "-v", f"{in_dir.resolve()}:/job/in:ro",
            "-v", f"{out_dir.resolve()}:/job/out",
            WORKER_IMAGE, "--in", "/job/in", "--out", "/job/out",
        ]

    def run_job(self, run_dir: Path, job: dict, work: Path) -> dict:
        in_dir = make_job(run_dir, job, work / job["requirement_id"] / "in")
        out_dir = work / job["requirement_id"] / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            proc = self._run(self.worker_cmd(in_dir, out_dir), capture_output=True, text=True,
                             timeout=JOB_TIMEOUT_S)
            (out_dir / "worker.log").write_text(proc.stdout + proc.stderr)
        except subprocess.TimeoutExpired:
            return missing_result(job, f"worker killed after {JOB_TIMEOUT_S} s")
        return collect_output(out_dir, run_dir, job)

    def run(self, run_dir: Path, jobs: list[dict]) -> list[dict]:
        work = Path(run_dir) / "worker-jobs"
        with ThreadPoolExecutor(PARALLEL_JOBS) as pool:
            return list(pool.map(lambda j: self.run_job(run_dir, j, work), jobs))


def run_with_workers(run_dir: Path, executor, faults: list[str] | None = None) -> dict:
    """Execute and fault-test a generation run with worker jobs. Same outputs as Phase 2/3."""
    from rra.faults import FAULTS

    run_dir = Path(run_dir)
    start = time.monotonic()
    jobs = jobs_for_run(run_dir, faults or list(FAULTS))
    results = executor.run(run_dir, jobs)
    assemble(run_dir, results, time.monotonic() - start, executor.info)
    return {"jobs": len(jobs), "seconds": round(time.monotonic() - start, 2)}
