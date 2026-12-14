"""pytest setup inside the runner container. Baked into the image as /work/conftest.py.

Gives generated tests the `kuksa` fixture and a time limit per test.
"""

import os
import signal
import time

import pytest

from rra.kuksa_api import KuksaGateway, KuksaUnavailable

HOST = os.environ.get("RRA_KUKSA_HOST", "kuksa")
PORT = int(os.environ.get("RRA_KUKSA_PORT", "55555"))
CONNECT_WAIT_S = 15   # the broker container may still be starting
TEST_TIMEOUT_S = int(os.environ.get("RRA_TEST_TIMEOUT_S", "20"))


@pytest.fixture(scope="session")
def kuksa():
    deadline = time.monotonic() + CONNECT_WAIT_S
    while True:
        gateway = KuksaGateway(HOST, PORT, timeout_s=5)
        try:
            gateway.connect()
            break
        except KuksaUnavailable:
            if time.monotonic() > deadline:
                raise  # reported as "not verified", never as "passed"
            time.sleep(0.5)
    yield gateway
    gateway.close()


class TestTimeout(Exception):
    pass


@pytest.fixture(autouse=True)
def time_limit():
    def on_alarm(signum, frame):
        raise TestTimeout(f"test took longer than {TEST_TIMEOUT_S} s")

    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.alarm(TEST_TIMEOUT_S)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)
