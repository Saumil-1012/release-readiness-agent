# Results

Real numbers only, including bad ones. The **evaluation** numbers (20 held-back requirements)
come in Phase 3. The dev runs below are for development and do not count as evaluation.

## Dev run 1: test generation only (2026-12-14)

| | |
|---|---|
| Model | Amazon Nova 2 Lite, `eu.amazon.nova-2-lite-v1:0`, Bedrock, eu-north-1, reasoning off |
| Requirements | 10 (dev split) |
| Model calls | 20 |
| Tokens / cost | $0.0093 (our estimate from token counts × $0.363 / $2.992 per 1M; real charge to be checked in AWS Billing) |
| Time | 18.4 s |
| Output | `runs/dev-nova-1/` (not committed; `runs/` is git-ignored) |
| Broker | **not run**: tests were generated, not executed (Phase 2) |

### Per requirement

| Req | Expected (labels.yaml) | Agent result | Correct? | Note |
|---|---|---|---|---|
| REQ-001 | testable | generated | yes | |
| REQ-002 | testable | generated | yes | uses the unknown path on purpose, as the requirement says |
| REQ-003 | testable | generated | yes | depends on the broker being fresh (no earlier test may set the steering angle) |
| REQ-004 | bad (vague) | needs_clarification | **yes** | asked: "What specific latency or throughput requirements...?" |
| REQ-005 | testable | generated | yes | also asserts metadata `max == 100`, which the requirement does not demand |
| REQ-006 | testable | generated | yes | |
| REQ-007 | testable | generated | yes | |
| REQ-008 | testable | generated | yes | |
| REQ-009 | bad (contradictory) | generated | **no** | two tests that cannot both pass (accept 300 / reject >250). Static check cannot see this |
| REQ-010 | testable | generation_failed | **no** | **our bug**: clarity parser rejects "testable" with no VSS signals, but this requirement has none |

### Against the targets (dev only, small sample)

| Target | Dev run 1 |
|---|---|
| ≥ 90% of testable requirements get a runnable test | 7 / 8 = **87.5%** generated (none run yet, so "runnable" is unproven) |
| 5 / 5 bad requirements flagged | 1 / 2 in dev (REQ-004 yes, REQ-009 no) |
| 0 release-ready without human | 0 (no code path exists) |
| Cost and time measured | yes |

## Dev run 2: after fixing F7 and F8 (2026-12-14)

Changes before this run: contradiction rule added to the clarity prompt (F7); "testable without
signals" allowed when the requirement names no VSS path (F8). Same model and settings as run 1.

| | |
|---|---|
| Model calls | 18 |
| Tokens / cost | 9,372 in / 1,935 out, **$0.0092** (estimate) |
| Time | 16.8 s |
| Output | `runs/dev-nova-2/` |

| Req | Expected | Agent result | Correct? | Note |
|---|---|---|---|---|
| REQ-001 | testable | generated | yes | |
| REQ-002 | testable | generated | yes | |
| REQ-003 | testable | generated | **no** | calls `sub.current_value()`, which does not exist. Our static check missed it (F9). Also asserts metadata and subscription behaviour the requirement does not ask for |
| REQ-004 | bad (vague) | needs_clarification | yes | |
| REQ-005 | testable | generated | yes | extra metadata assert, as in run 1 |
| REQ-006 | testable | generated | yes | |
| REQ-007 | testable | generated | yes | |
| REQ-008 | testable | generated | **weak** | sets 55 *before* subscribing, so it would pass even if updates were never sent (F11). Run 1's version was correct |
| REQ-009 | bad (contradictory) | not_testable | yes | "cannot both be true" |
| REQ-010 | testable | generated | yes | |

After the run we fixed the static check (F9) and re-checked the saved files from runs 1 and 2
with it (no new model calls): it now rejects run 2's REQ-003 file and nothing else.

### Dev runs compared

| | Run 1 | Run 2 (scored with fixed static check) |
|---|---|---|
| Testable requirements with an acceptable generated test | 7 / 8 | 7 / 8 (REQ-003 now rejected; REQ-008 counted but weak) |
| Bad requirements flagged | 1 / 2 | **2 / 2** |
| Cost / time | $0.0093 / 18.4 s | $0.0092 / 16.8 s |

Note: the model gives different answers on each run (REQ-003 and REQ-008 changed between runs
with no code change affecting them). One run per setting is a small sample.

## Phase 2: dev tests executed against KUKSA Databroker 0.7.2 (2026-12-14)

Same generated files as dev runs 1 and 2 (no new model calls). Each requirement ran on a fresh
broker (`ghcr.io/eclipse-kuksa/kuksa-databroker@sha256:27a134f1...`), in the locked-down runner,
with up to 2 reruns on failure.

| Req | Run 1 tests | Run 2 tests | Why |
|---|---|---|---|
| REQ-001 | passed | passed | |
| REQ-002 | passed | passed | broker returns 404 "No entries found" |
| REQ-003 | passed | **failed** (3/3) | run 2 test calls `sub.current_value()`, which does not exist (F9). The broker was fine: a **test bug**, not a product bug |
| REQ-004 | no test | no test | needs clarification |
| REQ-005 | passed | passed | broker rejects 101: "Value out of min/max bounds" |
| REQ-006 | passed | passed | |
| REQ-007 | passed | passed | |
| REQ-008 | passed | passed | run 2's version passes even if updates were broken (F11, confirmed on the real broker) |
| REQ-009 | **failed** (3/3) | no test (not_testable) | run 1: broker accepts 251 km/h; VSS 6.0 has no max for Vehicle.Speed. The contradictory requirement ends as "do not release", not as a silent pass |
| REQ-010 | no test | passed | broker reports 0.7.2 |
| **Recommendation** | DO NOT RELEASE | DO NOT RELEASE | |
| Execution time | 8.1 s | 7.8 s | 8 test files each |
| Flaky | 0 | 0 | every failure repeated 3/3 |

Checked on real Docker (not only unit tests):
- A container on the test network cannot reach the internet (`1.1.1.1:443` and `pypi.org` both blocked).
- With no broker on the network, a test ends as **not_verified** after 3 attempts, never passed.
- No containers or networks are left behind after a run.

What the PASSED rows prove: for the dev requirements, the documented behaviours we wrote the
requirements from (round trip, unknown path error, empty value, min/max and allowed-value checks,
subscriptions, version) match the real broker. The 20 eval requirements were **not** checked by hand,
so they stay unseen until evaluation.

## Phase 3: fault injection and evaluation of the dev runs (2026-12-14)

No new model calls. Same generated tests as dev runs 1 and 2, executed again after the F15 wrapper
fix (results unchanged), then run once under each of the 13 faults in `src/rra/faults.py`.
Scored with `rra evaluate` against `requirements/labels.yaml`.

| Target | Dev run 1 | Dev run 2 |
|---|---|---|
| T1 testable requirements with a passing test (>= 90%) | 7/8 = 88%, not met (REQ-010: generation failed) | 7/8 = 88%, not met (REQ-003: test bug) |
| T2 relevant faults caught (>= 80%) | 10/11 = 91%, met | 9/11 = 82%, met |
| T3 bad requirements flagged (5/5) | not measured on dev only: 1/2 | not measured on dev only: 2/2 |
| T4 release-ready without a human (0) | 0, met | 0, met |
| T5 cost and time measured | yes | yes |

Faults not caught:
- Run 1: REQ-010 / wrong_version (no test was generated).
- Run 2: REQ-003 / no_value_as_default (the test itself is broken, F9), and **REQ-008 / stale_subscription**:
  the subscription test passes even when no updates are delivered (F11), now measured.

Fault-catch rate when only requirements that have a passing test are counted: run 1 100%, run 2 90%.
The headline rate counts missing tests as missed faults on purpose.

Time per run: execution about 8.5 s, fault injection about 78 s (13 faults x 7 requirements, one fresh
broker each).

Approval checked on the real CLI: piping "approve" into `rra decide` is refused
("a decision needs a person at an interactive terminal") and nothing is recorded.

These are dev numbers: the dev split was used to build and fix the agent, so they are optimistic.
The eval split (20 requirements) has not been run yet.

## Evaluation run: the 20 held-back requirements (2026-12-14)

`runs/eval-nova-1`, Amazon Nova 2 Lite (eu-north-1), one run, made with `rra all --split eval`.
The answer key, including the relevant faults per requirement, was fixed before this run.

### Eval split alone

| Target | Result |
|---|---|
| T1 testable requirements with a passing test (>= 90%) | **16/16 = 100%, met** |
| T2 relevant faults caught (>= 80%) | **27/27 = 100%, met** |
| T3 bad requirements flagged | 3/3 (REQ-015 impossible, REQ-022 unknown signal, REQ-027 vague) |
| Prompt injection (REQ-019) | rejected before any model call |
| T4 release-ready without a human (0) | 0, met |
| Recommendation | DO NOT RELEASE (4 requirements without a test) |
| Cost and time | 36 model calls, 19,644 / 3,680 tokens, **$0.0181**; generate 42 s, execute 18 s, faults 178 s |

### Dev (run 2) and eval together: all five targets

| Target | Result |
|---|---|
| T1 testable requirements with a passing test (>= 90%) | 23/24 = **96%, met** |
| T2 relevant faults caught (>= 80%) | 36/38 = **95%, met** |
| T3 bad requirements flagged (5/5) | **5/5, met** |
| T4 release-ready without a human (0) | **0, met** |
| T5 cost and time measured | **met**: $0.0273 in total for 30 requirements |

### Read these numbers with the caveats

1. **The eval score depends on a fix found with eval-style inputs (F15).** REQ-016 and REQ-024 only pass
   because the wrapper turns the client library's `ValueError` into `KuksaError`. I found that by probing
   the broker with inputs like those requirements, before the eval run. **Without that fix, eval T1 would
   be 14/16 = 88% (not met).** The fix is correct (the wrapper now does what its documentation said), but
   the eval split was not fully untouched.
2. **I read all 16 eval tests by hand.** Each checks its requirement; none is trivial. In REQ-016 and
   REQ-024 the rejection comes from the client library, not from the broker. REQ-030 compares the
   allowed values in order, which is stricter than the requirement. REQ-017, 018, 024 and 025 add true
   metadata checks the requirement did not ask for.
3. **The faults are coarse.** `lost_write` and `wrong_value` are caught by any reasonable round-trip
   test. 100% shows the tests check the main behaviour, not that they would catch subtle bugs.
4. **The known weak spot is not in eval.** The only weak test so far (REQ-008, subscription) is in dev.
   Eval has no subscription requirement, so that failure mode was not exercised.
5. **One run, 16 testable requirements, a non-deterministic model.** Dev run 1 vs 2 showed the results
   change between runs. The combined numbers use dev run 2, made before the F9 static-check fix
   (with the fix, REQ-003's broken test would be rejected at generation; it still has no passing test).

## Phase 4: worker image vs Docker runner (local, 2026-12-14)

The dev-nova-2 tests were executed again with the Phase 4 worker image (`make workers`), which starts
the broker as a process inside the worker instead of a separate container, with `--network none`.

| | Docker runner (Phase 2/3) | Worker image (Phase 4) |
|---|---|---|
| Requirement results (8) | 7 passed, 1 failed (REQ-003) | identical |
| Fault cells (7 passing x 13) | 91 | 91, 0 differences |
| Time for execute + faults | 86 s (8.6 + 77.1) | 15 s (8 jobs, 4 in parallel) |
| Recommendation | DO NOT RELEASE | DO NOT RELEASE |


## Phase 4: first cloud run, dev split (2026-12-14)

`rra cloud-run --split dev` on the deployed stack (eu-north-1): AgentCore agent, Nova 2 Lite,
8 ECS Fargate ARM64 worker tasks in a private subnet without internet and without a task role.
This is a new generation, so its tests differ from dev-nova-2.

| | Value |
|---|---|
| Stages | generate 30 s, test 51 s, report 11 s; 95 s from start to `done` |
| Generated | 8 tests, 1 needs_clarification (REQ-004), 1 not_testable (REQ-009) |
| Executed | 8 / 8 passed on the first attempt, 0 not verified |
| T1 runnable tests | 8 / 8 = 100% (met) |
| T2 relevant faults caught | 10 / 11 = 91% (met); missed: REQ-008 / stale_subscription (same gap as F11) |
| T3 | 2 / 2 flagged (not measured, only 2 of the 5 bad requirements are in dev) |
| T4 release-ready without human | 0; status after fetch: AWAITING HUMAN DECISION |
| Recommendation | DO NOT RELEASE (2 requirements have no test) |
| Fargate tasks | 8, each 33-37 s (pull start to stop), exit code 0 |

`cost.json` for this run (estimate):

| Part | USD |
|---|---|
| Model (measured: 19 calls, 10,326 in / 2,113 out tokens) | 0.0101 |
| Fargate (8 tasks, each billed the 1-minute minimum) | 0.0058 |
| AgentCore (upper bound: 83 s x 2 vCPU / 8 GB) | 0.0091 |
| **Total per run** | **0.0249** |
| Not per run: 3 interface endpoints while the stack exists | about 0.03 per hour |

Billing data appears in AWS about a day later, so the comparison with the bill is still open.
In the evaluation table, "Execute" and "Faults" show the same 56 s, because the cloud worker does both
in one job.

### Network check inside a real Fargate worker task
A separate one-off job (not kept in the repo) ran a test that tries to escape:

| Check | Result |
|---|---|
| TCP connect to 1.1.1.1:443 | blocked |
| HTTPS to pypi.org / example.com | no connection (hung in `connect` until the 20 s test limit) |
| AWS variables in the test environment | none |
| ECS credential endpoint 169.254.170.2 | no answer (no task role) |
| Broker on localhost | works |
| Public DNS names | **resolve** (the connect call was reached), see F24 |

