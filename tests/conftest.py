import json

import pytest

from rra.config import REQUIREMENTS_FILE, VSS_FILE
from rra.llm import CostTracker
from rra.requirements import load_requirements
from rra.vss import SignalCatalogue


@pytest.fixture(scope="session")
def catalogue():
    return SignalCatalogue.from_file(VSS_FILE)


@pytest.fixture(scope="session")
def reqs():
    return {r.id: r for r in load_requirements(REQUIREMENTS_FILE)}


@pytest.fixture
def tracker():
    return CostTracker(max_cost_usd=10.0, max_calls=100,
                       input_price_per_mtok=4.0, output_price_per_mtok=20.0)


def clarity_json(verdict="testable", signals=("Vehicle.Speed",), question=None, reason="ok"):
    return json.dumps({"verdict": verdict, "reason": reason,
                       "signals": list(signals), "question": question})


GOOD_SPEED_TEST = '''```python
import math


def test_speed_round_trip(kuksa):
    kuksa.set("Vehicle.Speed", 42.0)
    assert math.isclose(kuksa.get("Vehicle.Speed"), 42.0)
```'''

# Looks like a test, but can never fail.
ALWAYS_PASSES_TEST = '''```python
def test_speed(kuksa):
    kuksa.set("Vehicle.Speed", 42.0)
    assert True
```'''
