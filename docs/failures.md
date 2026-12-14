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
- **Status:** not fixed in code. This is what Phase 3 fault injection is for: a "drop subscription
  updates" fault must make this test fail, and if it doesn't, the evaluation will count it as a miss.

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

### Open (not yet failures, but not verified)
- The 20 eval requirements have not been run against the broker (on purpose: held out).
- A test that passes on its first attempt is not rerun, so a test that *sometimes* fails can be
  reported as passed if it happened to pass once. Phase 3 can add a repeat option.
