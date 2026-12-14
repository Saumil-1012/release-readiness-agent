# Phase 3: fault injection, human approval, evaluation

## What exists after Phase 3

| Part | File | What it does |
|---|---|---|
| Fault layer | `src/rra/faults.py` | `FaultyGateway` sits between the tests and the real broker and breaks one behaviour (13 faults) |
| Fault runs | `src/rra/runner.py` (`run_faults`) | Runs every passing test once under every fault, in a fresh broker, and writes `faults.json` |
| Report | `src/rra/report.py` | New "Faults caught" column; a passing test that catches no fault blocks release |
| Approval | `src/rra/approval.py` | Interactive human decision, bound to a hash of the report, append-only log |
| Evaluation | `src/rra/evaluate.py` | Scores runs against the answer key and reports the five targets |
| Answer key | `requirements/labels.yaml` | Now also lists, per testable requirement, the faults a correct test must catch |
| Unit tests | `tests/test_faults.py`, `test_approval.py`, `test_evaluate.py` | 50 new tests, no Docker, model or key (121 in total) |

Commands:

```
make dev                                    # generate + execute + faults + report (uses the model)
make faults RUN=runs/<folder>               # fault injection on an existing run (no model)
make decide RUN=runs/<folder>               # a person approves or rejects
python -m rra.cli status --run runs/<folder>
make evaluate RUNS="runs/<dev> runs/<eval>" # score against the answer key
```

## How it works

### Fault injection

```
generated test --> kuksa fixture --> FaultyGateway(fault) --> KuksaGateway --> real broker
                                     (only if RRA_FAULT is set)
```

The runner starts the test container with `RRA_FAULT=<name>`. The fixture wraps the real gateway, and
everything not touched by that fault goes to the real broker unchanged. The faults imitate real bug
classes:

| Fault | Broken behaviour |
|---|---|
| `lost_write` | write acknowledged, never visible |
| `wrong_value` | reads return a corrupted value |
| `first_write_wins` | the first of several writes is kept, not the latest |
| `partial_batch_write` | a multi-signal write applies only the first signal |
| `accept_invalid` | out-of-range / not-allowed / wrong-type values are not rejected |
| `unknown_path_ok` | unknown paths read as "no value" instead of an error |
| `no_value_as_default` | a never-set signal reads as 0 / False / "" |
| `missing_timestamp` | values come without a timestamp |
| `float_precision` | doubles lose precision (stored as 32-bit) |
| `sign_lost` | negative numbers read back positive |
| `stale_subscription` | a subscription delivers the initial value, then nothing |
| `wrong_metadata` | wrong unit / data type, one allowed value missing |
| `wrong_version` | the server reports a wrong version |

A run under a fault is **caught** if any test fails, **missed** if all pass, and **not verified** if the
broker could not be reached.

### Who decides what counts

The runner applies every fault to every passing test; it doesn't know the answers. The answer key says
which faults break the behaviour each requirement describes (for example REQ-005 "volume 101 is
rejected" → `accept_invalid`). I wrote that list by hand from the requirement text, before any eval run.
The evaluation only scores those pairs.

### Human approval

- `rra decide` refuses to run without an interactive terminal, so CI, scripts and the agent can't decide.
- It shows the recommendation and reasons, then asks for approve/reject, the reviewer's name and a reason.
- Approving against "DO NOT RELEASE" requires typing `OVERRIDE`, and the decision is stored as an override.
- The decision stores the SHA-256 of `report.json`. `release_status()` says RELEASE-READY only if the
  decision is "approve" **and** the report is still byte-for-byte the one that was approved.
- Each decision goes to `<run>/decision.json` and is appended to `runs/decisions.jsonl`.

### Evaluation

`rra evaluate --run A [--run B ...]` merges the runs and computes:

- **T1:** testable requirements whose test passes on a correct broker.
- **T2:** relevant (requirement, fault) pairs caught. A missing or failing test counts as *not caught*.
  The rate among requirements that do have a passing test is shown too.
- **T3:** bad requirements flagged. It reports "not measured" unless all 5 are in the runs.
- **T4:** reports, decisions and statuses checked for release-ready without a recorded human approval.
- **T5:** model calls, tokens, cost and the time for each stage, per run.

## Why this design

- **Faults in the wrapper, not a network proxy.** Generated tests can only reach the broker through the
  `kuksa` fixture (the static check enforces this), so the wrapper really is the layer between tests and
  KUKSA. A gRPC proxy would need protobuf message rewriting: much more code, and harder to explain.
- **Measuring tests by breaking the system.** This is the idea behind mutation testing. A test that still
  passes when the behaviour is broken doesn't check that behaviour, however good its asserts look.
- **The answer key stays outside the agent.** The runner and report are label-free; only `evaluate.py`
  reads labels (a unit test enforces this). So the agent can't be tuned to the answers by accident.
- **Strict scores first.** Missing tests count as missed faults, so a weak generator can't look good by
  writing fewer tests.
- **Approval is a separate, human-only step with a content hash.** "Only a human can mark release-ready"
  is enforced in code: there's one function that writes decisions, a unit test proves nothing else
  calls it, and a changed report invalidates an old approval.

## Results

- Eval split (20 held-back requirements): 16/16 tests pass, 27/27 relevant faults caught, 3/3 bad
  requirements and the injection flagged, $0.0181.
- Dev run 2 and eval together: all five targets met (96% runnable, 95% faults caught, 5/5 bad flagged,
  0 release-ready without a human, cost and time measured; $0.0273 for 30 requirements).
- Important caveat: two eval tests pass only because of a wrapper fix found with eval-style inputs
  (F18); without it eval T1 is 14/16 = 88%. Details in `docs/results.md`.

## Honest limits

- The faults are imitations in our wrapper, not real broker bugs.
- Each fault run is one attempt; a flaky test could "catch" a fault by chance.
- The relevant-fault list is my judgement. It is written down and fixed before the eval run, but someone
  else might pick slightly different faults.
- `rra decide` trusts the typed name. There's no login; in a real team this would be an SSO identity
  or a signed approval in the CI system.

## Interview questions

**1. How do you know a generated test really checks its requirement?**
I break the behaviour on purpose and see whether the test notices. For example, REQ-008's test passed
normally but also passed when subscriptions stopped delivering updates (`stale_subscription`). So it
doesn't test the requirement, even though it looks reasonable. That's the idea behind mutation testing,
applied at the API boundary.

**2. Why don't you count all 13 faults for every test?**
A focused test shouldn't react to unrelated bugs. A version check has no reason to fail when writes are
lost. So I listed, per requirement, the faults that break the behaviour it describes, before any
evaluation run, and only those are scored. The report still shows the full count and warns if a test
catches nothing at all.

**3. How do you make sure only a human can mark a release as ready?**
Four things. The recommendation code can only output "do not release" or "ready for human review". The
decision command refuses to run without an interactive terminal. A unit test parses the source and fails
if any module other than the CLI calls the decision function. And the approval is tied to a hash of the
report, so changing the report afterwards cancels it. The evaluation also checks every run for a
release-ready state without a recorded reviewer.

**4. Your dev results are 88% and 82%. Why not tune the agent until they pass?**
The dev split is where I find and fix problems, so dev numbers are optimistic anyway. The 20 eval
requirements are held back and the answer key is fixed in advance, so the eval numbers are the honest
ones. The brief says to report real numbers even when they're bad; changing tests or targets to hit
90% would make the evaluation meaningless.

**5. What did you find when you tested against the real broker instead of mocks?**
The KUKSA client library rejects some values itself, for example "fast" for a float signal, and raises a
plain `ValueError` instead of a broker error. My wrapper promised one error type for every rejection, so
a correct test would have failed. I only found it by probing a live broker; the unit-test fakes behaved
the way I *thought* the system behaved. Now the wrapper converts it, and the issue is documented as F15.
