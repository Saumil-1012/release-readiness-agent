"""The ONLY KUKSA interface that generated tests may use.

Why a wrapper instead of letting tests call kuksa_client directly?
  - The static check can list every allowed method, so invented methods are caught (failure mode 2).
  - Phase 3 adds fault injection here, between the tests and the broker.
  - Errors are turned into two simple types: KuksaError (the broker said no)
    and KuksaUnavailable (we could not reach the broker -> "not verified").

Built on kuksa-client 0.6.0 `kuksa_client.grpc.VSSClient` (checked in the installed package).
Phase 1 status: written against the client code, NOT yet run against a live broker.
"""

import math
import queue
import threading
import time

from kuksa_client.grpc import Datapoint, VSSClient, VSSClientError

# gRPC status codes that mean "could not talk to the broker" rather than "broker said no".
_UNAVAILABLE_CODES = {4, 14}  # DEADLINE_EXCEEDED, UNAVAILABLE

ALLOWED_METHODS = {"get", "get_datapoint", "set", "set_many", "get_many",
                   "metadata", "subscription", "server_info"}
SUBSCRIPTION_METHODS = {"wait_for"}

API_DOC = '''
Tests receive a pytest fixture called `kuksa` (a KuksaGateway). Use ONLY these:

  kuksa.get(path) -> value or None          # current value; None if the signal has no value yet
  kuksa.get_datapoint(path) -> (value, timestamp)   # timestamp is a datetime or None
  kuksa.get_many([path, ...]) -> {path: value}
  kuksa.set(path, value) -> None            # set current value
  kuksa.set_many({path: value, ...}) -> None  # set several current values in one call
  kuksa.metadata(path) -> dict with keys: datatype (VSS spelling, e.g. "float", "int16",
                           "boolean", "string[]"), entry_type ("sensor", "actuator", "attribute"),
                           unit, min, max, allowed (list or None)
  kuksa.server_info() -> dict with keys: name, version
  with kuksa.subscription(path) as sub:     # subscribe to current value updates
      ...
      sub.wait_for(expected_value, timeout_s) -> bool   # True if that value arrived in time
                                                        # (the only method a subscription has)

Errors: if the broker rejects a request, the call raises KuksaError.
Import it with:  from rra.kuksa_api import KuksaError
Use pytest.raises(KuksaError) to check that something is rejected.
'''


# gRPC status code INVALID_ARGUMENT; the broker uses it for out-of-bounds values too.
INVALID_ARGUMENT = 3


class KuksaError(Exception):
    """The request was rejected: by the broker, or by the client library before sending
    (a value that cannot be converted to the signal's data type, e.g. "fast" for a float)."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class KuksaUnavailable(Exception):
    """The broker could not be reached. Results must be reported as 'not verified'."""


def _translate(exc: VSSClientError) -> Exception:
    code = exc.error.get("code")
    message = exc.error.get("message") or exc.error.get("reason") or str(exc.errors)
    if code in _UNAVAILABLE_CODES:
        return KuksaUnavailable(message)
    return KuksaError(code, message)


class Subscription:
    def __init__(self, host: str, port: int, path: str, timeout_s: float):
        self._client = VSSClient(host, port)  # timeout is passed per call
        self._path = path
        self._values: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._listen, daemon=True)

    def _listen(self):
        try:
            for updates in self._client.subscribe_current_values([self._path]):
                dp = updates.get(self._path)
                self._values.put(None if dp is None else dp.value)
        except Exception:  # stream closed when the subscription ends
            pass

    def __enter__(self):
        self._client.connect()
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._client.disconnect()

    def next_value(self, timeout_s: float):
        """Next update from the stream. Raises queue.Empty if none arrives in time."""
        return self._values.get(timeout=max(timeout_s, 0))

    def wait_for(self, expected, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                value = self.next_value(min(remaining, 0.05))
            except queue.Empty:
                continue
            if _same(value, expected):
                return True
        return False


def vss_name(kuksa_type: str) -> str:
    """KUKSA enum name -> VSS spelling, so metadata matches the VSS file: INT16 -> int16, FLOAT_ARRAY -> float[]."""
    name = kuksa_type.lower()
    return name[: -len("_array")] + "[]" if name.endswith("_array") else name


def _same(a, b) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b


class KuksaGateway:
    def __init__(self, host: str = "127.0.0.1", port: int = 55555, timeout_s: float = 5.0):
        self.host, self.port, self.timeout_s = host, port, timeout_s
        self._client = VSSClient(host, port)  # timeout is passed per call

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.close()

    def connect(self):
        try:
            self._client.connect()
            self._client.get_server_info()  # fails fast if the broker is not there
        except VSSClientError as exc:
            raise _translate(exc) from exc
        except Exception as exc:
            raise KuksaUnavailable(str(exc)) from exc

    def close(self):
        self._client.disconnect()

    def _call(self, fn, *args):
        try:
            return fn(*args, timeout=self.timeout_s)
        except VSSClientError as exc:
            raise _translate(exc) from exc

    def get_datapoint(self, path: str):
        dp = self._call(self._client.get_current_values, [path])[path]
        if dp is None:
            return None, None
        return dp.value, dp.timestamp

    def get(self, path: str):
        return self.get_datapoint(path)[0]

    def get_many(self, paths: list[str]) -> dict:
        values = self._call(self._client.get_current_values, list(paths))
        return {p: (None if dp is None else dp.value) for p, dp in values.items()}

    def set(self, path: str, value) -> None:
        self.set_many({path: value})

    def set_many(self, values: dict) -> None:
        try:
            self._call(self._client.set_current_values,
                       {p: Datapoint(v) for p, v in values.items()})
        except (ValueError, TypeError) as exc:
            # kuksa-client converts values to the signal's type before sending and raises
            # ValueError ("could not convert string to float", "Value out of range: -1").
            # For a test this is the same outcome as a broker rejection.
            raise KuksaError(INVALID_ARGUMENT, f"invalid value: {exc}") from exc

    def metadata(self, path: str) -> dict:
        md = self._call(self._client.get_metadata, [path])[path]
        restriction = md.value_restriction
        return {
            "datatype": vss_name(md.data_type.name),
            "entry_type": md.entry_type.name.lower(),
            "unit": md.unit,
            "min": restriction.min if restriction else None,
            "max": restriction.max if restriction else None,
            "allowed": restriction.allowed_values if restriction else None,
        }

    def server_info(self) -> dict:
        try:
            info = self._client.get_server_info(timeout=self.timeout_s)
        except VSSClientError as exc:
            raise _translate(exc) from exc
        return {"name": info.name, "version": info.version} if info else {}

    def subscription(self, path: str) -> Subscription:
        return Subscription(self.host, self.port, path, self.timeout_s)
