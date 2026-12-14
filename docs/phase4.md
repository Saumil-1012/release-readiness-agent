# Phase 4: AWS deployment, CI/CD, logging, cost tracking

## What exists after Phase 4

| Part | File | What it does |
|---|---|---|
| Test worker | `src/rra/worker.py`, `docker/worker.Dockerfile` | Runs ONE requirement's tests: fresh KUKSA broker process per attempt, 3 attempts, then the fault row |
| Job split / merge | `src/rra/jobs.py` | One job per requirement; puts the results back into `execution.json` / `faults.json` |
| Local executor | `jobs.LocalWorkerExecutor` | Runs jobs in the worker image with `--network none` (`make workers RUN=...`) |
| Cloud executor | `src/rra/cloud.py` | One ECS Fargate task per requirement, in parallel, private subnet, no AWS credentials in the task |
| Agent service | `src/rra/agent_app.py`, `docker/agent.Dockerfile` | AgentCore HTTP contract (`/ping`, `/invocations`); starts a run in the background, writes status to S3 |
| Cost | `src/rra/costs.py` | `cost.json` per run: model (measured), Fargate and AgentCore (seconds x list price) |
| Infrastructure | `infra/*.tf` | VPC without internet, VPC endpoints, S3, ECR, ECS, IAM, AgentCore runtime, budget |
| CI | `.github/workflows/ci.yml` | Lint, unit tests, secret scan, Terraform validate, ARM64 image build, worker self-test |
| Image push | `.github/workflows/deploy.yml` | Manual; GitHub OIDC (no stored AWS keys) pushes images to ECR |
| CLI | `rra workers`, `rra cloud-run`, `rra cloud-status`, `rra cloud-fetch` | |

## How it works

```
 your laptop                         AWS eu-north-1
 ───────────                         ──────────────────────────────────────────────────────────
 rra cloud-run ──InvokeAgentRuntime──► AgentCore Runtime (agent container, ARM64)
                                       │  1. generate tests with Nova 2 Lite (cost limit per run)
                                       │  2. for each requirement: put job in S3, ECS RunTask ──┐
                                       │  3. wait, collect results, report.md, cost.json        │
                                       │  4. upload the run folder to S3                        │
                                       ▼                                                        ▼
                                    S3 bucket ◄── pre-signed GET/PUT ── ECS Fargate worker tasks
                                                                         private subnet
                                                                         no internet, no NAT
                                                                         no task role
                                                                         broker + pytest inside
 rra cloud-status ── reads status.json from S3
 rra cloud-fetch  ── downloads the run to runs/cloud-<id>
 rra decide       ── a HUMAN approves or rejects, on the laptop only
```

**Why the worker has the broker inside.** In Phase 2 every attempt started a new broker *container*.
Fargate tasks cannot start containers (there is no Docker daemon), so the worker image carries the
official `databroker` binary copied from the pinned image (same digest as Phase 2) and starts it as a
*process* on `127.0.0.1` with a free port. A new process per attempt gives the same "no test sees
another test's data" guarantee. The retry and classification code is shared (`run_with_retries`,
`fault_row` in `runner.py`), so local and cloud results mean the same.

**Proof that nothing changed:** the dev-nova-2 tests were run both ways on this Mac.
Docker runner (Phase 2/3) vs worker image: 8 of 8 requirement results equal, 91 of 91 fault cells
equal, report identical apart from time and folder name. Worker run: 15 s, Docker runner: 86 s,
because no container is started per attempt.

**Strict network (failure mode 6).** The worker subnet has no internet gateway and no NAT. Its security
group allows outbound HTTPS only to the VPC endpoints (ECR API, ECR Docker, CloudWatch Logs) and to
S3 through the free gateway endpoint. A generated test that tries to call the internet has no route.
Locally the same is tested with `--network none`.

**No credentials in the test container.** The ECS task definition has no task role. The worker gets
two pre-signed URLs (GET its input, PUT its output, valid 1 hour). The pytest child process gets a
minimal environment built from scratch (`worker.pytest_env`); a test in a real container checked that
even an `AWS_SECRET_ACCESS_KEY` given to the worker is not visible to the tests.
Remaining risk, said plainly: the tests run as the same Linux user as the worker, so a malicious test
could read the worker's original environment from `/proc` and use the PUT URL to overwrite its own
result. It cannot reach anything else, and it could already fake its own result by lying in its
assertions; that is why the human reviews the tests and the report.

**The agent cannot approve (failure mode 8).** The service has only `start` and `status` actions;
anything else, including `approve`, returns an error. The decision is made with `rra decide` on the
reviewer's machine (interactive terminal only, Phase 3). On top of that, the S3 bucket policy denies
every `PutObject` on `*decision.json` and `*decisions.jsonl`, and the agent's IAM role has an explicit
deny for the same keys.

**Unavailable means not verified (failure mode 9).** A task that ECS refuses to start, that crashes,
that times out or that uploads nothing becomes `not_verified` with a note. A run that fails in any
stage writes `status.json` with `stage: failed` and "nothing was verified; this run must not be
released".

**Logging.** Every service log line is one JSON object (`event`, `run_id`, fields), so CloudWatch Logs
Insights can filter on them. The worker writes one `worker_done` line per job; worker logs are kept
14 days.

**Cost tracking (target 5).** `cost.json` per run:
- model: tokens from every response x price (measured, already limited per run, failure mode 7)
- Fargate: billed task seconds (image pull start to stop, 1 minute minimum) x vCPU and GB price
- AgentCore: run seconds x session size x price. AWS bills CPU only while it is active, so this is an
  **upper bound**
- not included, and listed in the file: VPC endpoint hours (fixed while the stack exists), S3, logs, ECR
  storage

**Infrastructure in two steps.** The AgentCore runtime needs an image that exists in ECR.
`make cloud-registry` creates the network, bucket, registries and roles; `make cloud-push` pushes the
images tagged with the git commit (tags are immutable); `make cloud-apply` creates the ECS task
definition and the AgentCore runtime. `make cloud-destroy` deletes everything (`force_delete` on ECR,
`force_destroy` on S3).

## Why this design

- **AgentCore for the agent, ECS for the tests.** The agent needs Bedrock and ECS APIs and is a long,
  mostly-waiting process: AgentCore bills CPU only when active and keeps the session alive while
  `/ping` says `HealthyBusy`. Generated code must never run there. ECS Fargate gives a fresh, short
  task per requirement in a network I control, with no credentials.
- **Pre-signed URLs instead of a task role.** It is the simplest way to give a container exactly two
  objects and nothing else, for one hour.
- **One AZ.** Interface endpoints are billed per endpoint per AZ. One AZ is a third of the cost of
  three; the trade-off (an AZ outage makes cloud runs "not verified") is fine for a demo.
- **Standard library HTTP server.** The AgentCore contract is two routes. `http.server` is enough and
  easy to explain; no framework to learn or patch.
- **State stays local.** One person and one demo stack: a remote state bucket would be one more thing to
  create and destroy. For a team, use an S3 backend with locking.
- **CI pushes images, people apply Terraform.** The brief says to ask before `terraform apply`. The
  push workflow is manual and can only push to two ECR repositories.

## What is verified, and what is not yet

Verified on this machine (free):
- 146 unit tests pass, without Docker, a model or an AWS account (fake AWS clients)
- worker image == Phase 2/3 Docker runner on dev-nova-2 (see above)
- worker container: no internet, no AWS variables visible to tests, broker on localhost
- agent container answers `/ping` and refuses `approve`
- `terraform validate` and `terraform plan`: 34 resources, no errors
- CI worker self-test (a real test, real broker, faults caught) passes locally

Verified in AWS (2026-12-14, one dev run, details in results.md):
- the AgentCore runtime started the image; the run went generate -> test -> report -> done in 95 s
- 8 Fargate tasks pulled their image through the VPC endpoints with no internet, wrote to `/scratch`
  as user 1000, and uploaded results through pre-signed URLs; 8/8 tests passed, T1 100%, T2 91%
- a test inside a real worker task could not open any internet connection and found no AWS
  credentials; public DNS names still resolve (F24)
- the downloaded run shows AWAITING HUMAN DECISION until `rra decide` is used locally

Not yet verified:
- the cost estimate ($0.025 per run) against the AWS bill, which arrives a day later

## Interview questions

**1. Why not run the tests inside the AgentCore runtime?**
The agent container has an IAM role that can call Bedrock and start ECS tasks, and it runs with
internet access. Generated code is untrusted. I keep it in a different place: a Fargate task in a
subnet with no route to the internet and no IAM role at all. If a generated test is malicious, the
worst it can do is change its own result file (the human review catches that) or leak a little data through DNS lookups, which is still open (F24).

**2. How do you keep a Fargate task without internet able to pull its image?**
VPC endpoints. `ecr.api` and `ecr.dkr` interface endpoints for the registry, the free S3 gateway
endpoint for the image layers (ECR stores them in S3), and a `logs` endpoint for CloudWatch. Private
DNS on the endpoints makes the normal AWS hostnames resolve to private IPs. One catch I hit in design:
pre-signed URLs must use the regional S3 host (`bucket.s3.eu-north-1.amazonaws.com`); the global host
would not go through the gateway endpoint.

**3. A run takes minutes. How does that fit an HTTP invocation?**
`/invocations` starts a background thread and returns a `run_id` at once. While the thread runs,
`/ping` answers `HealthyBusy`, which tells AgentCore the session is working so it does not end it after
the 15-minute idle timeout. Progress is written to `status.json` in S3, so the client reads status
from S3 instead of invoking the agent again. `max_lifetime` of 1 hour caps a stuck session.

**4. How do you know the cloud executor gives the same results as the local one?**
Both use the same functions for retries, flaky/failed/not-verified classification and the fault row.
The worker and the ECS executor only change *where* `run_attempt` runs. I ran the dev tests through
the worker image and compared every requirement result and all 91 fault cells with the Phase 3 run:
no differences. The cloud executor is tested with fake ECS/S3 clients, including crashed tasks,
refused tasks and tasks that hit the wait limit; all become `not_verified`.

**5. How do you control cost?**
Per run: the model cost limit from Phase 1, at most 3 attempts per test, a 30-minute wait limit that
stops ECS tasks, and a 1-hour maximum session lifetime. Per account: an AWS Budget with email alerts.
Fixed cost is the three interface endpoints (about $0.03 per hour together), so the stack is meant to
be created for a demo and destroyed with one command. Every run writes `cost.json`, and I compare its
estimate with the AWS bill.
