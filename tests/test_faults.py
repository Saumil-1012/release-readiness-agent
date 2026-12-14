"""Fault-injection layer, tested against an in-memory fake broker (no Docker).

For each fault: a correct check of the affected behaviour passes on the plain gateway
and fails through FaultyGateway.
"""

import queue

import pytest

from rra.faults import FAULTS, FaultyGateway
from rra.kuksa_api import INVALID_ARGUMENT, KuksaError

CATALOGUE = {
    "Vehicle.Speed": {"datatype": "float", "unit": "km/h", "max": None, "allowed": None},
    "Vehicle.Cabin.Infotainment.Media.Volume": {"datatype": "uint8", "unit": "percent", "max": 100, "allowed": None},
    "Vehicle.Cabin.Door.Row1.DriverSide.IsOpen": {"datatype": "boolean", "unit": None, "max": None, "allowed": None},
    "Vehicle.Body.Windshield.Front.Wiping.Mode": {"datatype": "string", "unit": None, "max": None,
                                                  "allowed": ["OFF", "SLOW", "FAST"]},
    "Vehicle.Powertrain.Transmission.CurrentGear": {"datatype": "int8", "unit": None, "max": None, "allowed": None},
    "Vehicle.CurrentLocation.Latitude": {"datatype": "double", "unit": "degrees", "max": 90, "allowed": None},
}


class FakeSubscription:
    def __init__(self, broker, path):
        self._q = queue.Queue()
        self._q.put(broker.values.get(path))
        broker.subscribers.setdefault(path, []).append(self._q)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def next_value(self, timeout_s):
        return self._q.get(timeout=max(timeout_s, 0.001))

    def wait_for(self, expected, timeout_s):
        try:
            while True:
                if self.next_value(timeout_s) == expected:
                    return True
        except queue.Empty:
            return False


class FakeBroker:
    """Behaves like the real gateway for the calls the faults touch."""

    def __init__(self):
        self.values, self.subscribers = {}, {}

    def _check(self, path):
        if path not in CATALOGUE:
            raise KuksaError(404, "No entries found for the provided path")

    def set_many(self, values):
        for path, value in values.items():
            self._check(path)
            md = CATALOGUE[path]
            if md["max"] is not None and value > md["max"] or md["allowed"] and value not in md["allowed"]:
                raise KuksaError(INVALID_ARGUMENT, "Value out of bounds")
        for path, value in values.items():
            self.values[path] = value
            for q in self.subscribers.get(path, []):
                q.put(value)

    def get_datapoint(self, path):
        self._check(path)
        value = self.values.get(path)
        return value, ("2026-12-14T00:00:00Z" if value is not None else None)

    def get_many(self, paths):
        for p in paths:
            self._check(p)
        return {p: self.values.get(p) for p in paths}

    def metadata(self, path):
        self._check(path)
        md = CATALOGUE[path]
        return {"datatype": md["datatype"], "entry_type": "sensor", "unit": md["unit"],
                "min": None, "max": md["max"], "allowed": md["allowed"]}

    def server_info(self):
        return {"name": "databroker", "version": "0.7.2"}

    def subscription(self, path):
        return FakeSubscription(self, path)

    def close(self):
        pass


def get(k, path):
    return k.get_datapoint(path)[0]


def round_trip(k):
    k.set_many({"Vehicle.Speed": 42.0})
    assert get(k, "Vehicle.Speed") == 42.0


def bool_round_trip(k):
    k.set_many({"Vehicle.Cabin.Door.Row1.DriverSide.IsOpen": True})
    assert get(k, "Vehicle.Cabin.Door.Row1.DriverSide.IsOpen") is True


def latest_wins(k):
    k.set_many({"Vehicle.Speed": 10.0})
    k.set_many({"Vehicle.Speed": 20.0})
    assert get(k, "Vehicle.Speed") == 20.0


def batch_write(k):
    k.set_many({"Vehicle.Speed": 30.0, "Vehicle.Cabin.Door.Row1.DriverSide.IsOpen": True})
    assert get(k, "Vehicle.Cabin.Door.Row1.DriverSide.IsOpen") is True


def rejects_invalid(k):
    with pytest.raises(KuksaError):
        k.set_many({"Vehicle.Cabin.Infotainment.Media.Volume": 101})


def unknown_path_errors(k):
    with pytest.raises(KuksaError):
        k.get_datapoint("Vehicle.Speedometer.Foo")


def batch_with_unknown_errors(k):
    with pytest.raises(KuksaError):
        k.get_many(["Vehicle.Speed", "Vehicle.Speedometer.Foo"])


def unset_has_no_value(k):
    assert get(k, "Vehicle.Speed") is None


def has_timestamp(k):
    k.set_many({"Vehicle.Speed": 12.5})
    assert k.get_datapoint("Vehicle.Speed")[1] is not None


def double_precision(k):
    k.set_many({"Vehicle.CurrentLocation.Latitude": 48.137154})
    assert abs(get(k, "Vehicle.CurrentLocation.Latitude") - 48.137154) < 1e-9


def negative_gear(k):
    k.set_many({"Vehicle.Powertrain.Transmission.CurrentGear": -1})
    assert get(k, "Vehicle.Powertrain.Transmission.CurrentGear") == -1


def subscriber_gets_update(k):
    with k.subscription("Vehicle.Speed") as sub:
        k.set_many({"Vehicle.Speed": 55.0})
        assert sub.wait_for(55.0, 0.2)


def metadata_is_right(k):
    md = k.metadata("Vehicle.Body.Windshield.Front.Wiping.Mode")
    assert md["datatype"] == "string" and md["allowed"] == ["OFF", "SLOW", "FAST"]


def version_is_right(k):
    assert k.server_info()["version"] == "0.7.2"


CHECK_FOR_FAULT = {
    "lost_write": round_trip,
    "wrong_value": bool_round_trip,
    "first_write_wins": latest_wins,
    "partial_batch_write": batch_write,
    "accept_invalid": rejects_invalid,
    "unknown_path_ok": batch_with_unknown_errors,
    "no_value_as_default": unset_has_no_value,
    "missing_timestamp": has_timestamp,
    "float_precision": double_precision,
    "sign_lost": negative_gear,
    "stale_subscription": subscriber_gets_update,
    "wrong_metadata": metadata_is_right,
    "wrong_version": version_is_right,
}


def test_every_fault_has_a_check():
    assert set(CHECK_FOR_FAULT) == set(FAULTS)


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_check_passes_on_correct_broker_and_fails_under_fault(fault):
    check = CHECK_FOR_FAULT[fault]
    check(FakeBroker())  # a correct broker: must pass
    with pytest.raises((AssertionError, pytest.fail.Exception)):
        check(FaultyGateway(FakeBroker(), fault))


def test_unknown_path_ok_also_hides_single_read_errors():
    with pytest.raises((AssertionError, pytest.fail.Exception)):
        unknown_path_errors(FaultyGateway(FakeBroker(), "unknown_path_ok"))


@pytest.mark.parametrize("fault", sorted(set(FAULTS) - {"wrong_version"}))
def test_faults_only_break_their_own_behaviour(fault):
    """The version check is unrelated to all other faults, so it must still pass."""
    version_is_right(FaultyGateway(FakeBroker(), fault))


def test_other_errors_are_not_swallowed_by_accept_invalid():
    with pytest.raises(KuksaError):
        FaultyGateway(FakeBroker(), "accept_invalid").set_many({"Vehicle.Speedometer.Foo": 1})


def test_unknown_fault_name_is_refused():
    with pytest.raises(ValueError):
        FaultyGateway(FakeBroker(), "no_such_fault")
