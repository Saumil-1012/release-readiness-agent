# Failures and changes

What went wrong, why, and what we changed. Newest last.

## Phase 1

### F1. The KUKSA README described an API that is not released
- **What:** The kuksa-python-sdk README (main branch) shows `from kuksa_client.v2 import KuksaClient`.
  The latest PyPI release, `kuksa-client` 0.6.0, has no `v2` module.
- **Why:** The README documents unreleased code on the main branch.
- **Change:** Read the installed package instead and built on `kuksa_client.grpc.VSSClient`, which the
  release does contain (it's marked deprecated, but it is still supported). Lesson: trust the installed
  package over the README.

### F2. I guessed a constructor argument
- **What:** My first version of `kuksa_api.py` called `VSSClient(host, port, timeout=...)`.
  That argument does not exist.
- **Why:** I assumed it from other client libraries instead of checking.
- **Change:** Caught it by reading `BaseVSSClient.__init__`. The timeout is now passed on each call
  (`timeout=` goes to the gRPC call). This is exactly failure mode 2, made by the developer
  instead of the agent.

### F3. "Unknown signal means not testable" was the wrong rule
- **What:** The plan was to mark any requirement that mentions an unknown VSS path as `not_testable`
  without asking the model. But REQ-002 names an unknown path *on purpose* (to test the error),
  while REQ-022 is bad *because* its path is unknown. One regex rule can't tell them apart.
- **Change:** The model now gets the facts ("this path does not exist in the catalogue") and decides.
  The static check allows an unknown path only if the requirement text names it.
  Unit test: `test_unknown_path_allowed_only_when_the_requirement_names_it`.

### F4. No way to pay for Claude; switched the default model to Amazon Nova
- **What:** No Anthropic API key or credits. The AWS account is on the Free plan with $140 credits,
  but Claude on Bedrock is sold through AWS Marketplace, which Free plan credits generally don't cover.
- **Change:** Added `NovaLLM` (Amazon Nova 2 Lite via the Bedrock Converse API), which AWS sells
  itself, so credits apply. It's now the default provider. The Claude providers stay in the code.
- **Consequence:** results are for Nova 2 Lite, a smaller, cheaper model than Claude Opus. If the scores
  are low, that's a real result about this model, not something to hide.
- **Small doc issue found:** the AWS model card's sample code calls `amazon.nova-2-lite-v1:0` in
  us-east-1, but the same page's region table says in-region calls are not supported there. We use the
  inference profile `us.amazon.nova-2-lite-v1:0`.

### F5. First real call crashed instead of reporting "not verified"
- **What:** Credentials from `aws login` need the extra package `botocore[crt]`. Without it, creating
  the Bedrock client raised an error *in the constructor*, outside our error handling, so the program
  crashed instead of returning `not_verified` (failure mode 9).
- **Change:** Installed and pinned `botocore[crt]`. The Nova client is now created on first use inside
  `complete()`, so any credential error becomes `ModelUnavailable`.
  Regression test: `test_nova_credential_error_at_client_creation_is_not_a_crash`.
- **Lesson:** one cheap real call before a full run found two problems the unit tests could not.

### F6. Account home region is eu-north-1
- **What:** `aws login` reported that the account only allows regional services in its home region,
  eu-north-1. Our default was us-east-1.
- **Change:** `.env` uses region `eu-north-1` and the EU inference profile `eu.amazon.nova-2-lite-v1:0`
  (price set to $0.363 / $2.992 per 1M tokens for that region).

### F7. Dev run 1: contradictory requirement not flagged (REQ-009)
- **What:** Nova called REQ-009 testable and wrote two tests: "accept 300" and "reject >250".
  Both can't pass. The static check only looks at each test on its own, so it can't see this.
- **Change:** added a general rule to the clarity prompt: if the conditions cannot all be true at the
  same time, the requirement is contradictory -> not_testable. Dev run 2: REQ-009 flagged.
  This was tuned on dev data. None of the 20 eval requirements is of the contradictory kind,
  so it cannot inflate the evaluation score directly.

### F8. Dev run 1: our own rule blocked a valid requirement (REQ-010)
- **What:** `parse_answer` rejects a "testable" verdict with no VSS signals. That rule was meant to stop
  vague requirements from being guessed, but REQ-010 (server version) is valid and uses no signal.
  The rule is too broad; this is our bug, not the model's.
- **Change:** "no signals" is allowed only if the requirement mentions no VSS path. The static check
  skips the "uses the requirement's signal" rule when there are none. The existing unit test for
  this rule used REQ-004 (which mentions no path), so it now uses REQ-001. That is a test change,
  made because the rule it tested was wrong, not to improve a score. New test:
  `test_requirement_without_any_signal_can_be_testable`. Dev run 2: REQ-010 generated.

### F9. Static check missed an invented method on the subscription object
- **What:** In dev run 2, Nova wrote `sub.current_value()`. Subscriptions only have `wait_for`.
  The static check only checked methods called on `kuksa`, so this passed (failure mode 2).
- **Change:** names bound by `with kuksa.subscription(...) as NAME` may only call `wait_for`.
  Test: `test_invented_subscription_method_is_rejected`. Re-checked runs 1 and 2: only this file is caught.

### F10. Our own API description was inconsistent
- **What:** The prompt shows the model VSS data (`"datatype": "int16"`), but the wrapper's metadata
  returned KUKSA enum names (`"INT16"`). A generated test asserting `"int16"` would have failed
  against a correct broker.
- **Change:** the wrapper now returns VSS spelling (`int16`, `float[]`, `sensor`), the same as the VSS
  file. Test: `test_metadata_type_names_use_vss_spelling`.

### F11. A generated test that cannot fail on the thing it tests (REQ-008, run 2)
- **What:** The subscription test sets 55 *before* subscribing, then waits for 55. The first message of a
  subscription is the current value, so the test passes even if update notifications are broken
  (failure mode 1). The static check cannot see this kind of logic error.
- **Status:** not fixed in code, now measured. In Phase 3 the `stale_subscription` fault (a subscription
  that delivers only the value at subscribe time) does **not** make this test fail. The evaluation
  counts it as a missed fault, and it is one of the 2 misses in dev run 2.

## Phase 2

### F12. "docker: command not found" although Docker Desktop was running
- **What:** Docker Desktop puts its command in `~/.docker/bin`, which was not on this shell's PATH.
- **Change:** the runner looks for `docker` on PATH and then in `~/.docker/bin`; the Makefile does the same.

### F13. FAILED cannot tell a product bug from a test bug
- **What:** REQ-003 (run 2) is FAILED because the *test* calls a method that does not exist; the broker
  behaved correctly. The report shows both kinds of failure the same way.
- **Status:** not fixed. Each FAILED row links to evidence (pytest.log shows `AttributeError` here);
  a human must read it. The recommendation is still correct: something is not proven, so do not release.
  Possible later fix: label errors raised inside the test code (AttributeError, TypeError, NameError)
  as "test error" separately.

### F14. A wrapper fix made a generated test pass
- **What:** run 2's REQ-003 file also asserts `datatype == "int16"`. Before F10 our wrapper returned
  "INT16", so this assert would have failed against a correct broker. After F10 it passes.
- **Why this is OK:** the fix makes our API match the VSS spelling we show the model; it was made
  before running, for the reason in F10, not after seeing this test fail. Recorded so it is visible.

## Phase 3

### F15. The KUKSA client rejects some values itself, with a different error type
- **What:** For a wrong type ("fast" for the float `Vehicle.Speed`) or a negative value for an unsigned
  signal, kuksa-client 0.6.0 raises a plain `ValueError` while converting the value, before anything is
  sent to the broker. Our API description tells the model that every rejection raises `KuksaError`.
  A correct test (`pytest.raises(KuksaError)`) would have failed against a correct system.
- **How found:** a probe against a live broker while designing the faults. The probe used inputs like
  the eval requirements REQ-016 and REQ-024, so this was found by looking at eval-style cases; no eval
  test had been generated or run.
- **Change:** `KuksaGateway.set_many` turns these into `KuksaError(3, "invalid value: ...")`, the same
  code the broker uses for out-of-bounds values. This makes the wrapper match its own documentation;
  it does not change any test or target. Dev results did not change (no dev requirement hits this path).

### F16. "Not met (2/2)" for the bad-requirements target on the dev split
- **What:** The first evaluation of a dev run printed "T3 not met (2/2)". The dev split only contains
  2 of the 5 bad requirements, so 5 of 5 cannot be judged there. The text made a correct result look
  like a failure.
- **Change:** if a run set does not contain all 5 bad requirements, T3 is reported as "not measured"
  with the partial count. The target itself (5 of 5) is unchanged.

### F17. One "faults caught" number per test would mislead
- **What:** A good test for "speed round trip" should fail on `lost_write` but has no reason to fail on
  `wrong_version`. Counting all 13 faults would punish focused tests.
- **Change:** the runner applies every fault to every passing test (it does not know the answers), but
  the evaluation only scores the faults that a human listed for each requirement in the answer key,
  fixed before any eval run. The report still shows "caught / 13" and warns when a test catches 0.

### F18. The eval split was not completely untouched
- **What:** The F15 wrapper fix was found by probing the broker with inputs modelled on eval requirements
  REQ-016 and REQ-024. In the eval run those two tests pass because of the fix; without it, eval T1
  would be 14/16 (88%) instead of 16/16.
- **Why it matters:** a held-out set is only fully honest if nothing was changed after looking at it.
  No generated eval test, prompt or answer was looked at, but the inputs were.
- **What I did:** kept the fix (it makes the wrapper match its own documentation) and report both numbers
  in results.md. A cleaner process next time: probe only with dev inputs, or write new held-out
  requirements after all fixes.

## Phase 4

### F19. Fargate cannot start containers, so the Phase 2 design does not move to the cloud
- **What:** The Docker runner starts a broker container and a runner container per attempt. A Fargate
  task has no Docker daemon, so it cannot do that.
- **Change:** a worker image that holds the official broker binary (copied from the same pinned image
  digest) and pytest. Each attempt starts a fresh broker *process* on localhost. Retry and
  classification code is shared with the Docker runner. Checked: same results on dev-nova-2
  (8/8 requirements, 91/91 fault cells).

### F20. A missing broker binary crashed the worker instead of reporting "not verified"
- **What:** `subprocess.Popen` raises `FileNotFoundError` when the binary is missing; the first worker
  version let that escape.
- **Change:** caught; the attempt returns no results, which is classified `not_verified`. Unit test added.

### F21. Pre-signed URLs used the global S3 host
- **What:** boto3 made URLs like `bucket.s3.amazonaws.com`. The worker subnet reaches S3 only through
  the regional gateway endpoint, so these URLs could fail without internet. Found while designing, by
  printing a URL locally; never deployed.
- **Change:** the S3 client is created with the regional endpoint; URLs are now
  `bucket.s3.eu-north-1.amazonaws.com`.

### F22. Read-only root filesystem and a non-root user on Fargate
- **What:** The worker needs a writable folder. AWS docs: an ECS bind-mount volume is owned by root
  with mode 0755 unless the image declares a `VOLUME` at that path, whose owner is copied. User 1000
  could not have written to it.
- **Change:** the image creates `/scratch` owned by uid 1000 and declares `VOLUME ["/scratch"]`;
  `TMPDIR` points there. Locally the same layout is used (`--tmpfs /scratch,uid=1000`). Not yet seen
  on Fargate (see Open).

### F23. ruff 0.17 changed its default rules
- **What:** after upgrading the linter, 20 new findings appeared in code that had not changed.
- **Change:** the rule set is now written in `pyproject.toml` (errors, pyflakes, imports, bugbear),
  so a linter upgrade cannot silently change what CI checks.

### F24. Public DNS still resolves inside the "no internet" subnet
- **What:** In a real Fargate worker, `urlopen("https://pypi.org")` got as far as `sock.connect`, so
  the name was resolved by the VPC's DNS resolver. The connection itself never opened (no route), but
  a malicious test could still leak small amounts of data by asking for names like
  `<data>.attacker.example`, because DNS queries leave the VPC through the AWS resolver.
- **Also:** my own check test timed out (20 s limit) instead of failing fast, because `urlopen`
  tries every address of the name with 5 s each. The result (no connection) is right; the test was slow.
- **Not changed yet:** the fix is Route 53 Resolver DNS Firewall with an allow list (only the AWS
  service names the worker needs). It costs extra per million queries and per rule group, so it is
  listed here instead of added silently.

### Open (not yet failures, but not verified)
- The 20 eval requirements have not been run against the broker (on purpose: held out).
- A test that passes on its first attempt is not rerun, so a test that *sometimes* fails can be
  reported as passed if it happened to pass once.
- Each fault run is a single attempt. A flaky test could look like it "caught" a fault by chance.
  No flaky test has been seen so far, but this is not ruled out.
- The faults are imitations inside our wrapper, not bugs inside the broker. They show whether a test
  checks the behaviour; they do not show that the broker is free of other bugs.
- Phase 4 cost: the estimate in `cost.json` has not been compared with the AWS bill yet (billing data
  arrives about a day later).
- A malicious generated test runs as the same Linux user as the worker, so it could read the worker's
  start-up environment (the pre-signed URLs) and overwrite its own result. It holds no AWS credentials
  and has no internet.
