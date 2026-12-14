"""Phase 4: run worker jobs on ECS Fargate, and move run folders to and from S3.

For each requirement (all in parallel):

    1. upload the job's input bundle to s3://BUCKET/runs/<run_id>/jobs/<REQ>/in.tar.gz
    2. make two pre-signed URLs: GET for that input, PUT for .../out.tar.gz (1 hour each)
    3. ECS RunTask with the two URLs as environment variables
         - private subnet, no public IP, no NAT: the task cannot reach the internet
         - the task definition has NO task role: the container holds no AWS credentials
    4. wait until every task has stopped, download each output, assemble the run

A task that fails to start, crashes, or uploads nothing becomes "not_verified", never "passed".

The AWS clients are passed in, so unit tests use fakes and need no AWS account.
"""

import json
import tarfile
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rra.jobs import bundle, collect_output, make_job, missing_result

URL_EXPIRY_S = 3600
POLL_S = 10
WAIT_LIMIT_S = 1800            # give up on tasks after 30 min (they are stopped, not left running)
DESCRIBE_BATCH = 100           # DescribeTasks takes at most 100 task ARNs per call


@dataclass(frozen=True)
class CloudConfig:
    """Everything the executor needs, from the environment Terraform sets (see infra/)."""
    region: str
    bucket: str
    cluster: str
    task_definition: str
    container_name: str
    subnets: list[str]
    security_groups: list[str]
    worker_image: str

    @classmethod
    def from_env(cls, env) -> "CloudConfig":
        return cls(
            region=env["RRA_AWS_REGION"],
            bucket=env["RRA_BUCKET"],
            cluster=env["RRA_ECS_CLUSTER"],
            task_definition=env["RRA_TASK_DEFINITION"],
            container_name=env.get("RRA_WORKER_CONTAINER", "worker"),
            subnets=env["RRA_SUBNETS"].split(","),
            security_groups=env["RRA_SECURITY_GROUPS"].split(","),
            worker_image=env.get("RRA_WORKER_IMAGE", ""),
        )


def s3_client(region: str):
    """S3 client whose pre-signed URLs use the REGIONAL host, which the VPC's S3 gateway
    endpoint routes privately. The global host would need internet access."""
    import boto3
    from botocore.config import Config

    return boto3.client("s3", region_name=region,
                        endpoint_url=f"https://s3.{region}.amazonaws.com",
                        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))


def task_seconds(task: dict) -> float:
    """Billed Fargate time: from image pull start to task stop (AWS bills per second)."""
    start = task.get("pullStartedAt") or task.get("createdAt")
    stop = task.get("stoppedAt")
    if not (isinstance(start, datetime) and isinstance(stop, datetime)):
        return 0.0
    return max(0.0, (stop - start).total_seconds())


class EcsExecutor:
    def __init__(self, config: CloudConfig, run_id: str, ecs, s3, sleep=time.sleep):
        self.config = config
        self.run_id = run_id
        self.ecs, self.s3, self._sleep = ecs, s3, sleep
        self.task_log: list[dict] = []   # one entry per task, used for cost tracking

    @property
    def info(self) -> dict:
        return {"type": "ecs fargate arm64, private subnet, no task role",
                "image": self.config.worker_image, "image_id": self.config.worker_image}

    def key(self, req_id: str, name: str) -> str:
        return f"runs/{self.run_id}/jobs/{req_id}/{name}"

    def start(self, run_dir: Path, job: dict, work: Path) -> str | None:
        """Upload the input and start one task. Returns the task ARN, or None if refused."""
        req = job["requirement_id"]
        in_dir = make_job(run_dir, job, work / req / "in")
        tar_path = bundle(in_dir, work / req / "in.tar.gz")
        self.s3.upload_file(str(tar_path), self.config.bucket, self.key(req, "in.tar.gz"))
        in_url = self.s3.generate_presigned_url(
            "get_object", Params={"Bucket": self.config.bucket, "Key": self.key(req, "in.tar.gz")},
            ExpiresIn=URL_EXPIRY_S)
        out_url = self.s3.generate_presigned_url(
            "put_object", Params={"Bucket": self.config.bucket, "Key": self.key(req, "out.tar.gz"),
                                  "ContentType": "application/gzip"},
            ExpiresIn=URL_EXPIRY_S)
        resp = self.ecs.run_task(
            cluster=self.config.cluster,
            taskDefinition=self.config.task_definition,
            launchType="FARGATE",
            count=1,
            networkConfiguration={"awsvpcConfiguration": {
                "subnets": self.config.subnets,
                "securityGroups": self.config.security_groups,
                "assignPublicIp": "DISABLED"}},
            overrides={"containerOverrides": [{
                "name": self.config.container_name,
                "environment": [{"name": "RRA_INPUT_URL", "value": in_url},
                                {"name": "RRA_OUTPUT_URL", "value": out_url}]}]},
            startedBy=f"rra-{self.run_id}"[:36],
            tags=[{"key": "rra-run", "value": self.run_id},
                  {"key": "requirement", "value": req}],
            propagateTags="TASK_DEFINITION",
        )
        tasks = resp.get("tasks") or []
        return tasks[0]["taskArn"] if tasks else None

    def wait(self, arns: list[str]) -> dict[str, dict]:
        """Poll until every task has stopped. Tasks still running at the limit are stopped."""
        deadline = time.monotonic() + WAIT_LIMIT_S
        done: dict[str, dict] = {}
        while True:
            pending = [a for a in arns if a not in done]
            for i in range(0, len(pending), DESCRIBE_BATCH):
                resp = self.ecs.describe_tasks(cluster=self.config.cluster,
                                               tasks=pending[i:i + DESCRIBE_BATCH])
                for task in resp.get("tasks", []):
                    if task.get("lastStatus") == "STOPPED":
                        done[task["taskArn"]] = task
            if len(done) == len(arns):
                return done
            if time.monotonic() > deadline:
                for arn in arns:
                    if arn not in done:
                        self.ecs.stop_task(cluster=self.config.cluster, task=arn,
                                           reason="rra: wait limit reached")
                return done
            self._sleep(POLL_S)

    def fetch(self, run_dir: Path, job: dict, work: Path) -> dict:
        req = job["requirement_id"]
        out_dir = work / req / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        tar_path = work / req / "out.tar.gz"
        try:
            self.s3.download_file(self.config.bucket, self.key(req, "out.tar.gz"), str(tar_path))
        except Exception as exc:  # no output uploaded: the task never finished its job
            return missing_result(job, f"no output from the worker task ({type(exc).__name__})")
        with tarfile.open(tar_path, "r:gz") as tar:
            tar.extractall(out_dir, filter="data")
        return collect_output(out_dir, run_dir, job)

    def run(self, run_dir: Path, jobs: list[dict]) -> list[dict]:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            arns: dict[str, str | None] = {}
            for job in jobs:
                try:
                    arns[job["requirement_id"]] = self.start(run_dir, job, work)
                except Exception as exc:
                    print(json.dumps({"event": "task_start_failed",
                                      "requirement_id": job["requirement_id"],
                                      "error": type(exc).__name__}))
                    arns[job["requirement_id"]] = None
            stopped = self.wait([a for a in arns.values() if a])
            results = []
            for job in jobs:
                arn = arns[job["requirement_id"]]
                if not arn:
                    results.append(missing_result(job, "ECS did not start the worker task"))
                    continue
                task = stopped.get(arn, {})
                self.task_log.append({
                    "requirement_id": job["requirement_id"], "task": arn,
                    "seconds": round(task_seconds(task), 1),
                    "stop_code": task.get("stopCode", ""),
                    "exit_code": (task.get("containers") or [{}])[0].get("exitCode"),
                })
                results.append(self.fetch(run_dir, job, work))
            return results


def upload_run(s3, bucket: str, run_id: str, run_dir: Path) -> int:
    """Copy a run folder (tests, evidence, report) to s3://bucket/runs/<run_id>/result/."""
    count = 0
    for path in sorted(Path(run_dir).rglob("*")):
        if path.is_file() and "worker-jobs" not in path.parts:
            key = f"runs/{run_id}/result/{path.relative_to(run_dir).as_posix()}"
            s3.upload_file(str(path), bucket, key)
            count += 1
    return count


def download_run(s3, bucket: str, run_id: str, dest: Path) -> int:
    """Copy a finished cloud run into a local folder, so `rra decide` can be used on it."""
    prefix = f"runs/{run_id}/result/"
    count = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(prefix):]
            target = (dest / rel).resolve()
            if not str(target).startswith(str(dest.resolve())):
                continue  # never write outside the destination folder
            target.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, obj["Key"], str(target))
            count += 1
    return count
