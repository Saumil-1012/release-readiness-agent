<!-- Copied from runs/dev-nova-2/report.md (runs/ is not committed). Evidence paths are relative to that run folder. -->

# Traceability report

Created: 2026-12-14T16:07:02.004453+00:00  
Run: `runs/dev-nova-2`

## Recommendation: DO NOT RELEASE

> The agent only recommends. Marking a release as release-ready needs a human decision.

Reasons:

- REQ-003: FAILED
- REQ-004: no test (needs_clarification - question for the author: What specific response time threshold (e.g., in milliseconds) defines 'fast enough' for vehicle applications?)
- REQ-009: no test (not_testable)

A PASSED test shows the broker did what the test checked. It does not prove the test
checks the whole requirement. "Faults caught" shows how many of the deliberately broken
behaviours (listed at the end) made the test fail. Most faults break behaviour a given
requirement does not mention, so a good test catches only a few; 0 means the test
probably checks nothing. Which faults *should* be caught is scored by `rra evaluate`.

## Requirements

| Requirement | Title | Test | Result | Attempts | Faults caught | Evidence |
|---|---|---|---|---|---|---|
| REQ-001 | Current value round trip for vehicle speed | tests/test_req_001.py | PASSED | 1 | 2 / 13 | evidence/REQ-001 |
| REQ-002 | Unknown signal path is rejected | tests/test_req_002.py | PASSED | 1 | 1 / 13 | evidence/REQ-002 |
| REQ-003 | Signal without data has no value | tests/test_req_003.py | FAILED | 3 | - | evidence/REQ-003 |
| REQ-004 | Fast response | - | NO TEST | 0 | - | - |
| REQ-005 | Volume above maximum is rejected | tests/test_req_005.py | PASSED | 1 | 1 / 13 | evidence/REQ-005 |
| REQ-006 | Allowed wiping mode is accepted | tests/test_req_006.py | PASSED | 1 | 2 / 13 | evidence/REQ-006 |
| REQ-007 | Boolean door state round trip | tests/test_req_007.py | PASSED | 1 | 3 / 13 | evidence/REQ-007 |
| REQ-008 | Subscribers receive updates | tests/test_req_008.py | PASSED | 1 | 2 / 13 | evidence/REQ-008 |
| REQ-009 | Speed limits | - | NO TEST | 0 | - | - |
| REQ-010 | Server reports its version | tests/test_req_010.py | PASSED | 1 | 1 / 13 | evidence/REQ-010 |

## Details

### REQ-001: Current value round trip for vehicle speed
- Generation: generated (test passed static check)
- `test_set_and_get_speed_current_value`: PASSED, attempts ['passed']
- Faults caught: lost_write, wrong_value
- Faults not caught: first_write_wins, partial_batch_write, accept_invalid, unknown_path_ok, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata, wrong_version

### REQ-002: Unknown signal path is rejected
- Generation: generated (test passed static check)
- `test_nonexistent_path_returns_error`: PASSED, attempts ['passed']
- Faults caught: unknown_path_ok
- Faults not caught: lost_write, wrong_value, first_write_wins, partial_batch_write, accept_invalid, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata, wrong_version

### REQ-003: Signal without data has no value
- Generation: generated (test passed static check)
- `test_unset_signal_returns_none`: PASSED, attempts ['passed', 'passed', 'passed']
- `test_unset_signal_datapoint_returns_none_value`: PASSED, attempts ['passed', 'passed', 'passed']
- `test_unset_signal_metadata_is_available`: PASSED, attempts ['passed', 'passed', 'passed']
- `test_unset_signal_subscription_initial_value_is_none`: FAILED, attempts ['failed', 'failed', 'failed']: AttributeError: 'Subscription' object has no attribute 'current_value'

### REQ-004: Fast response
- Generation: needs_clarification (The requirement states that the Databroker should respond 'fast enough', but does not specify what 'fast enough' means in terms of time or performance metrics.)
- Question for the author: What specific response time threshold (e.g., in milliseconds) defines 'fast enough' for vehicle applications?

### REQ-005: Volume above maximum is rejected
- Generation: generated (test passed static check)
- `test_volume_max_rejection`: PASSED, attempts ['passed']
- Faults caught: accept_invalid
- Faults not caught: lost_write, wrong_value, first_write_wins, partial_batch_write, unknown_path_ok, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata, wrong_version

### REQ-006: Allowed wiping mode is accepted
- Generation: generated (test passed static check)
- `test_set_and_get_fast_wiping_mode`: PASSED, attempts ['passed']
- Faults caught: lost_write, wrong_value
- Faults not caught: first_write_wins, partial_batch_write, accept_invalid, unknown_path_ok, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata, wrong_version

### REQ-007: Boolean door state round trip
- Generation: generated (test passed static check)
- `test_req_007_set_and_get_boolean`: PASSED, attempts ['passed']
- Faults caught: lost_write, wrong_value, first_write_wins
- Faults not caught: partial_batch_write, accept_invalid, unknown_path_ok, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata, wrong_version

### REQ-008: Subscribers receive updates
- Generation: generated (test passed static check)
- `test_subscribe_to_vehicle_speed_current_value`: PASSED, attempts ['passed']
- Faults caught: lost_write, wrong_value
- Faults not caught: first_write_wins, partial_batch_write, accept_invalid, unknown_path_ok, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata, wrong_version

### REQ-009: Speed limits
- Generation: not_testable (The requirement is contradictory: it states that Vehicle.Speed must accept 300 km/h but also reject any value above 250 km/h, which cannot both be true.)

### REQ-010: Server reports its version
- Generation: generated (test passed static check)
- `test_server_version`: PASSED, attempts ['passed']
- Faults caught: wrong_version
- Faults not caught: lost_write, wrong_value, first_write_wins, partial_batch_write, accept_invalid, unknown_path_ok, no_value_as_default, missing_timestamp, float_precision, sign_lost, stale_subscription, wrong_metadata

## Run facts

- Generation: 18 model calls, $0.0092, 16.76 s
- Execution: 8.56 s
- Broker image: `ghcr.io/eclipse-kuksa/kuksa-databroker@sha256:27a134f15e3caf79156c72434123babb26e9b80bd5423434c85061d074f74658`
- Runner image: `sha256:e4a296aa6a5d25da13943be9d7bccd368d74d73928926e50386f00f132ceb381`
- Fault injection: 77.14 s

## Injected faults

- `lost_write`: a write is acknowledged but never becomes visible to reads
- `wrong_value`: reads return a corrupted value (number +1, boolean flipped, text changed)
- `first_write_wins`: after several writes, reads return the first value instead of the latest
- `partial_batch_write`: a write of several signals in one call only applies the first one
- `accept_invalid`: invalid values (out of range, not allowed, wrong type) are not rejected
- `unknown_path_ok`: reading an unknown path returns no value instead of an error
- `no_value_as_default`: a signal that was never set reads as 0 / False / "" instead of no value
- `missing_timestamp`: values are returned without a timestamp
- `float_precision`: floating-point values lose precision (stored as 32-bit float)
- `sign_lost`: negative numbers are read back as positive
- `stale_subscription`: a subscription delivers the value at subscribe time, then no updates
- `wrong_metadata`: metadata reports a wrong unit and data type, and drops an allowed value
- `wrong_version`: the server reports a wrong version
