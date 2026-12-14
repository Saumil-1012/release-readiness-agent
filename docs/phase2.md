# Phase 2: isolated test runner and traceability report

## What exists after Phase 2

| Part | File | What it does |
|---|---|---|
| Runner image | `docker/runner.Dockerfile` | Python 3.12 slim + pytest + kuksa-client + our wrapper only. Runs as user 1000 |
| Test setup | `docker/runner_conftest.py` | Baked into the image: the `kuksa` fixture (waits up to 15 s for the broker) and a 20 s limit per test |
| Secret filter | `.dockerignore` | Keeps `.env`, `.venv`, `runs/`, `.git` out of every image |
| Runner | `src/rra/runner.py` | Fresh broker per attempt, locked-down test container, reruns, flaky / not-verified rules, evidence |
| Report | `src/rra/report.py` | requirement -> test -> result -> evidence, in `report.md` and `report.json`; rule-based recommendation |
| CLI | `src/rra/cli.py` | `execute --run`, `report --run`, `all --split dev` |
| Example | `docs/example-traceability-report.md` | Real report from dev run 2 |
| Unit tests | `tests/test_runner.py`, `tests/test_report.py` | 20 more tests, no Docker needed (71 in total) |

## How it works

```
for each requirement that has a test file:
    for attempt in 1..3:
        docker network create --internal rra-net-XXXX          # no internet
        docker run -d  kuksa-databroker:0.7.2 --insecure        # fresh broker, alias "kuksa"
        docker run --rm rra-runner:dev  (locked down, see below) pytest -> junit.xml
        save junit.xml, pytest.log, broker.log  -> runs/<run>/evidence/REQ-XXX/attempt-N/
        remove broker and network (always, even on errors)
        if every test passed: stop
```

The test container runs with: `--network` (only the internal network), `--read-only` filesystem,
`--cap-drop ALL`, `--security-opt no-new-privileges`, `--memory 512m --cpus 1 --pids-limit 128`,
`--user 1000:1000`, the test file mounted **read-only**, a 120 s limit for the whole container, a 20 s limit
per test, and exactly two environment variables (`RRA_KUKSA_HOST`, `RRA_TEST_TIMEOUT_S`).

**Result rules** (per test, over its attempts):

| Outcomes | Result |
|---|---|
| passed on attempt 1 | passed |
| failed or errored, then passed | **flaky**, never counted as passed |
| broker unreachable (`KuksaUnavailable`) every time, or no junit at all | **not_verified** |
| otherwise | failed |

A requirement gets the worst result of its tests (failed > flaky > not_verified > passed).

**Recommendation rules** (`report.recommend`): "READY FOR HUMAN REVIEW" only if every requirement in the
run PASSED. Anything else (failed, flaky, not verified, no test, needs clarification) gives
"DO NOT RELEASE" with one reason per requirement. The report has `human_decision: null`; nothing in
Phase 2 can fill it.

One command for the whole local flow: `make dev` (generate with the model, run in Docker, write the report).
To re-run existing tests without the model: `make execute RUN=runs/dev-nova-2`.

## Why this design

- **Fresh broker per attempt.** Tests change broker state (REQ-008 sets the speed, REQ-003 needs an unset
  signal). Sharing one broker would make results depend on test order. Starting a broker takes about 1 s.
- **Two containers instead of running pytest on my laptop.** Generated code is untrusted. In the
  container it has no internet, no access to my files or `.env`, and no AWS credentials.
- **Rerun only on failure.** It finds tests that fail randomly without tripling the time for good tests.
  The limit (a test that passes once by luck is not rerun) is written down in failures.md.
- **Rule-based recommendation, not the model.** It's deterministic, easy to test, and it can't be talked into
  approving a release by an injected instruction.
- **junit.xml as the interface.** It's pytest's standard output format, so the runner doesn't depend on pytest internals.
- **Docker is called through the `docker` CLI with an injectable `run` function.** Unit tests replace it with a
  fake and check the exact commands (for example that `--internal` and `--read-only` are always there),
  without Docker.

## Verified on real Docker (not only unit tests)

- Every wrapper method against a live 0.7.2 broker (values, timestamps, 404 on unknown path, min/max and
  allowed-value rejections, VSS-spelled metadata, subscriptions).
- A new subscription immediately receives the current value, which confirms F11 (REQ-008 run 2 is a weak test).
- From the test network, `1.1.1.1:443` and `pypi.org` are unreachable.
- With no broker, the result is `not_verified` after 3 attempts.
- No containers or networks are left after a run.

## Honest limits

- FAILED does not say whether the product or the test is wrong (F13). A human reads the evidence.
- PASSED proves the broker did what the test checked, not that the test checks the whole requirement.
  Fault injection in Phase 3 measures that.
- A test that passes on its first attempt is never rerun.
- The broker image runs without TLS or authorization (`--insecure`), which is fine on an internet-less test
  network but is not a production setup.

## Interview questions

**1. How do you stop generated test code from doing something harmful?**
Two layers. Before running: the static check rejects imports like `os`/`socket`, `open`, `eval` and
unknown APIs. While running: the code runs in a container with no internet (`--internal` network),
a read-only filesystem, no Linux capabilities, no privilege escalation, memory/CPU/process limits, a
non-root user, time limits, and no secrets in its environment or image. I tested the "no internet" claim by
trying to connect from inside, not just by trusting the flag.

**2. What is the difference between failed, flaky and not verified, and why does it matter?**
Failed: the test failed every time it ran. Flaky: it failed at least once and passed at least once. We
can't trust it, so it's never counted as a pass. Not verified: we couldn't reach the broker, so we
know nothing. If unreachable counted as failed, outages would look like product bugs; if it counted as
passed, we would ship untested software.

**3. Why start a new broker for every attempt?**
So no test depends on what another test did. REQ-003 checks that an unset signal has no value. That's
only true on a fresh broker. It also means a rerun really is a new, independent try.

**4. Your report says "DO NOT RELEASE" for dev run 2. Is the product broken?**
Not necessarily. REQ-003 failed because the generated test called a method that doesn't exist, which is a
test bug. REQ-004 and REQ-009 have no test because they're vague and contradictory. The report says
what is *not proven*; a human uses the evidence links to decide which items are product problems.
That limit is documented (F13).

**5. How do you test Docker logic without Docker in CI?**
The runner calls Docker through one function I can replace. In unit tests a fake records every command
and writes fake junit files, so I can simulate passing, failing, flaky, timeouts and "no broker" in
milliseconds, and assert security flags are always present. Real Docker is tested separately with a few
end-to-end runs.
