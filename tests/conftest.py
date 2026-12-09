"""Shared fixtures. Keeps every test on the loopback interface.

No test may reach the bank: a test that forgets ``base_url`` must fail
instead of sending a request, a DeviceId or a login to the real host.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator

import pytest

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _host_of(address: object) -> object:
    return address[0] if isinstance(address, tuple) else address


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Refuse any connection whose target is not a loopback address."""

    def connect(self: socket.socket, address: object) -> object:
        if _host_of(address) not in _LOOPBACK:
            raise AssertionError(f"a test tried to connect to a non-loopback address: {address!r}")
        return _real_connect(self, address)

    def connect_ex(self: socket.socket, address: object) -> object:
        if _host_of(address) not in _LOOPBACK:
            raise AssertionError(f"a test tried to connect to a non-loopback address: {address!r}")
        return _real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    yield
