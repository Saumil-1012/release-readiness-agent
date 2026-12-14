"""Fixture for the CI worker self-test: a real test against the real broker in the worker image.
Not collected by the unit tests (the fixtures folder has no conftest with a kuksa fixture)."""


def test_speed_written_is_read_back(kuksa):
    kuksa.set("Vehicle.Speed", 42.0)
    assert kuksa.get("Vehicle.Speed") == 42.0
