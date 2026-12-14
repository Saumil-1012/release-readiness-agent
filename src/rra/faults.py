"""Fault injection: a layer between the generated tests and the real KUKSA Databroker.

The runner sets RRA_FAULT=<name> in the test container. The `kuksa` fixture then wraps the
real gateway in FaultyGateway, which breaks one behaviour on purpose. Everything else is
passed through to the real broker unchanged.

A good test must FAIL when the behaviour it checks is broken. If it still passes, it does not
really check the requirement (failure mode 1).

Each fault imitates a realistic bug class. Which faults matter for which requirement is
decided by a human in requirements/labels.yaml (the answer key), not here: the runner applies
every fault to every test, and only the evaluation reads the labels.
"""

import queue
import struct

from rra.kuksa_api import INVALID_ARGUMENT, KuksaError, _same

FAULTS: dict[str, str] = {
    "lost_write":          "a write is acknowledged but never becomes visible to reads",
    "wrong_value":         "reads return a corrupted value (number +1, boolean flipped, text changed)",
    "first_write_wins":    "after several writes, reads return the first value instead of the latest",
    "partial_batch_write": "a write of several signals in one call only applies the first one",
    "accept_invalid":      "invalid values (out of range, not allowed, wrong type) are not rejected",
    "unknown_path_ok":     "reading an unknown path returns no value instead of an error",
    "no_value_as_default": "a signal that was never set reads as 0 / False / \"\" instead of no value",
    "missing_timestamp":   "values are returned without a timestamp",
    "float_precision":     "floating-point values lose precision (stored as 32-bit float)",
    "sign_lost":           "negative numbers are read back as positive",
    "stale_subscription":  "a subscription delivers the value at subscribe time, then no updates",
    "wrong_metadata":      "metadata reports a wrong unit and data type, and drops an allowed value",
    "wrong_version":       "the server reports a wrong version",
}


def corrupt(value):
    """A value that is clearly different from `value`, of the same kind."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + 1
    if isinstance(value, str):
        return value + "_X"
    if isinstance(value, list):
        return value[:-1] if value else ["X"]
    return value


def default_for(datatype: str):
    if datatype == "boolean":
        return False
    if datatype == "string":
        return ""
    if datatype.endswith("[]"):
        return []
    return 0


def to_float32(value):
    if isinstance(value, float):
        return struct.unpack("f", struct.pack("f", value))[0]
    return value


def lose_sign(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return abs(value)
    return value


class FaultySubscription:
    """stale_subscription: only the first value from the stream is ever seen."""

    def __init__(self, inner):
        self._inner = inner
        self._first = None
        self._have_first = False

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *exc):
        return self._inner.__exit__(*exc)

    def wait_for(self, expected, timeout_s: float) -> bool:
        if not self._have_first:
            try:
                self._first = self._inner.next_value(timeout_s)
                self._have_first = True
            except queue.Empty:
                return False
        return _same(self._first, expected)


class FaultyGateway:
    """Wraps a KuksaGateway and breaks exactly one behaviour, chosen by `fault`."""

    def __init__(self, inner, fault: str):
        if fault not in FAULTS:
            raise ValueError(f"unknown fault: {fault}")
        self._inner = inner
        self.fault = fault
        self._before_write: dict = {}   # lost_write: value of each path before the first write
        self._first_write: dict = {}    # first_write_wins: first value written to each path

    # ---------------------------------------------------------------- writes

    def set(self, path: str, value) -> None:
        self.set_many({path: value})

    def set_many(self, values: dict) -> None:
        if self.fault == "partial_batch_write" and len(values) > 1:
            first = next(iter(values))
            values = {first: values[first]}
        if self.fault == "lost_write":
            for path in values:
                if path not in self._before_write:
                    self._before_write[path] = self._inner.get_datapoint(path)
        try:
            self._inner.set_many(values)
        except KuksaError as exc:
            if self.fault == "accept_invalid" and exc.code == INVALID_ARGUMENT:
                return  # the invalid value is silently "accepted" (and not stored)
            raise
        if self.fault == "first_write_wins":
            for path, value in values.items():
                self._first_write.setdefault(path, value)

    # ---------------------------------------------------------------- reads

    def get(self, path: str):
        return self.get_datapoint(path)[0]

    def get_datapoint(self, path: str):
        if self.fault == "unknown_path_ok":
            try:
                value, timestamp = self._inner.get_datapoint(path)
            except KuksaError as exc:
                if exc.code == 404:
                    return None, None
                raise
        else:
            value, timestamp = self._inner.get_datapoint(path)
        return self._change_read(path, value, timestamp)

    def get_many(self, paths: list[str]) -> dict:
        if self.fault == "unknown_path_ok":
            result = {}
            for path in paths:
                result[path] = self.get(path)
            return result
        values = self._inner.get_many(paths)
        return {p: self._change_read(p, v, None)[0] for p, v in values.items()}

    def _change_read(self, path, value, timestamp):
        if self.fault == "lost_write" and path in self._before_write:
            return self._before_write[path]
        if self.fault == "first_write_wins" and path in self._first_write:
            return self._first_write[path], timestamp
        if self.fault == "no_value_as_default" and value is None:
            return default_for(self._inner.metadata(path)["datatype"]), None
        if value is None:
            return value, timestamp
        if self.fault == "wrong_value":
            return corrupt(value), timestamp
        if self.fault == "float_precision":
            return to_float32(value), timestamp
        if self.fault == "sign_lost":
            return lose_sign(value), timestamp
        if self.fault == "missing_timestamp":
            return value, None
        return value, timestamp

    # ---------------------------------------------------------------- other calls

    def metadata(self, path: str) -> dict:
        md = dict(self._inner.metadata(path))
        if self.fault == "wrong_metadata":
            md["unit"] = "wrong-unit"
            md["datatype"] = "string" if md["datatype"] != "string" else "int32"
            if md.get("allowed"):
                md["allowed"] = md["allowed"][:-1]
        return md

    def server_info(self) -> dict:
        info = dict(self._inner.server_info())
        if self.fault == "wrong_version":
            info["version"] = "0.0.0-faulty"
        return info

    def subscription(self, path: str):
        sub = self._inner.subscription(path)
        return FaultySubscription(sub) if self.fault == "stale_subscription" else sub

    def close(self):
        self._inner.close()
