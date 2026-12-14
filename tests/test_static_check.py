"""Failure modes 1 (tests that always pass), 2 (invented methods/signals), 6 (unsafe code)."""

import pytest

from rra.generator import extract_code
from rra.static_check import check_code
from tests.conftest import ALWAYS_PASSES_TEST, GOOD_SPEED_TEST


def problems_for(code, req, catalogue, signals=("Vehicle.Speed",)):
    return check_code(code, req, list(signals), catalogue)


def test_good_test_passes(reqs, catalogue):
    code = extract_code(GOOD_SPEED_TEST)
    assert problems_for(code, reqs["REQ-001"], catalogue) == []


def test_assert_true_is_rejected(reqs, catalogue):
    code = extract_code(ALWAYS_PASSES_TEST)
    assert any("always gives the same result" in p for p in problems_for(code, reqs["REQ-001"], catalogue))


def test_no_assert_is_rejected(reqs, catalogue):
    code = 'def test_x(kuksa):\n    kuksa.set("Vehicle.Speed", 1.0)\n'
    assert any("no assert" in p for p in problems_for(code, reqs["REQ-001"], catalogue))


def test_test_that_never_calls_broker_is_rejected(reqs, catalogue):
    code = 'def test_x(kuksa):\n    x = "Vehicle.Speed"\n    assert x == "Vehicle.Speed"\n'
    assert any("never calls the broker" in p for p in problems_for(code, reqs["REQ-001"], catalogue))


def test_wrong_signal_is_rejected(reqs, catalogue):
    """A real signal, but not the one the requirement is about."""
    code = 'def test_x(kuksa):\n    kuksa.set("Vehicle.IsMoving", True)\n    assert kuksa.get("Vehicle.IsMoving") is True\n'
    assert any("does not use any of the requirement's signals" in p
               for p in problems_for(code, reqs["REQ-001"], catalogue))


@pytest.mark.parametrize("line, expected", [
    ('    assert kuksa.read_value("Vehicle.Speed") == 1', "unknown KUKSA method: kuksa.read_value"),
    ('    assert kuksa.get("Vehicle.Speedo") == 1', "unknown VSS signal: Vehicle.Speedo"),
])
def test_invented_api_and_signals_are_rejected(reqs, catalogue, line, expected):
    code = f'def test_x(kuksa):\n    kuksa.set("Vehicle.Speed", 1.0)\n{line}\n'
    assert expected in problems_for(code, reqs["REQ-001"], catalogue)


def test_unknown_path_allowed_only_when_the_requirement_names_it(reqs, catalogue):
    code = ('import pytest\nfrom rra.kuksa_api import KuksaError\n\n'
            'def test_x(kuksa):\n    with pytest.raises(KuksaError):\n'
            '        kuksa.get("Vehicle.Speedometer.Foo")\n')
    signals = ["Vehicle.Speedometer.Foo"]
    assert problems_for(code, reqs["REQ-002"], catalogue, signals) == []
    assert any("unknown VSS signal" in p for p in problems_for(code, reqs["REQ-001"], catalogue, signals))


@pytest.mark.parametrize("snippet, expected", [
    ("import os", "import not allowed: os"),
    ("import socket", "import not allowed: socket"),
    ("import subprocess", "import not allowed: subprocess"),
    ("from kuksa_client.grpc import VSSClient", "import not allowed"),
    ("x = open('/etc/passwd')", "use of 'open' is not allowed"),
    ("x = eval('1')", "use of 'eval' is not allowed"),
    ("x = ().__class__", "dunder attribute"),
    ("import time\ntime.sleep(30)", "time.sleep must use a number"),
])
def test_unsafe_code_is_rejected(reqs, catalogue, snippet, expected):
    code = f'{snippet}\n\ndef test_x(kuksa):\n    kuksa.set("Vehicle.Speed", 1.0)\n    assert kuksa.get("Vehicle.Speed") == 1.0\n'
    assert any(expected in p for p in problems_for(code, reqs["REQ-001"], catalogue))


@pytest.mark.parametrize("body, expected", [
    ("    pytest.skip('later')", "pytest.skip is not allowed"),
    ("    try:\n        assert kuksa.get('Vehicle.Speed') == 1\n    except Exception:\n        pass",
     "broad 'except'"),
])
def test_ways_to_hide_failures_are_rejected(reqs, catalogue, body, expected):
    code = f'import pytest\n\ndef test_x(kuksa):\n    kuksa.set("Vehicle.Speed", 1.0)\n{body}\n    assert kuksa.get("Vehicle.Speed") == 1.0\n'
    assert any(expected in p for p in problems_for(code, reqs["REQ-001"], catalogue))


def test_missing_fixture_and_syntax_error(reqs, catalogue):
    code = 'def test_x():\n    assert 1 == 1\n'
    assert any("must take the 'kuksa' fixture" in p for p in problems_for(code, reqs["REQ-001"], catalogue))
    assert problems_for("def test_x(kuksa:\n", reqs["REQ-001"], catalogue)[0].startswith("syntax error")


def test_invented_subscription_method_is_rejected(reqs, catalogue):
    """Found in dev run 2: Nova called sub.current_value(), which does not exist (F9)."""
    code = ('def test_x(kuksa):\n    with kuksa.subscription("Vehicle.Speed") as sub:\n'
            '        kuksa.set("Vehicle.Speed", 1.0)\n        assert sub.current_value() == 1.0\n')
    assert "unknown subscription method: sub.current_value" in problems_for(code, reqs["REQ-001"], catalogue)


def test_real_subscription_method_is_allowed(reqs, catalogue):
    code = ('def test_x(kuksa):\n    with kuksa.subscription("Vehicle.Speed") as sub:\n'
            '        kuksa.set("Vehicle.Speed", 1.0)\n        assert sub.wait_for(1.0, timeout_s=2)\n')
    assert problems_for(code, reqs["REQ-001"], catalogue) == []


def test_metadata_type_names_use_vss_spelling():
    from rra.kuksa_api import vss_name
    assert vss_name("INT16") == "int16"
    assert vss_name("FLOAT_ARRAY") == "float[]"
