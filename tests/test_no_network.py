"""The tests themselves must never reach the bank (see conftest.py)."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from tejaratapi import TejaratClient, TransportError, constants

from .mockbank import MockBank

# TEST-NET-1 (RFC 5737): reserved for documentation and routed nowhere.
_NOT_A_BANK = "https://192.0.2.1/api/"


@pytest.fixture
def bank() -> Iterator[MockBank]:
    with MockBank() as server:
        yield server


def test_a_connection_to_a_non_loopback_address_is_refused() -> None:
    """The guard is what stands between a forgotten base_url and the real bank."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        with pytest.raises(AssertionError, match="non-loopback"):
            sock.connect(("192.0.2.1", 443))


def test_the_default_url_is_the_bank_and_a_client_on_it_is_refused(
    tmp_path: Path,
) -> None:
    """A client that forgets base_url would talk to the bank; the guard stops it.

    The client below is built the way a careless test would build it, but
    with an address that is not the bank. The guard refuses the connection
    before a packet leaves the machine.
    """
    assert constants.BASE_URL == "https://mbt.tejaratbank.ir/api/"
    client = TejaratClient(
        lambda: ("user", "pass"),
        base_url=_NOT_A_BANK,
        device_id_path=tmp_path / "device-id",
        session_path=tmp_path / "session.json",
        device_type="TestMaker TestModel",
        os_version="14",
    )
    with pytest.raises(AssertionError, match="non-loopback"):
        client.balance()
    # Nothing was written: the guard fires before the first request is sent.
    assert not (tmp_path / "session.json").exists()


def test_the_mock_bank_on_loopback_is_still_reachable(bank: MockBank, tmp_path: Path) -> None:
    client = TejaratClient(
        lambda: ("user", "pass"),
        base_url=bank.url,
        device_id_path=tmp_path / "device-id",
        session_path=tmp_path / "session.json",
        device_type="TestMaker TestModel",
        os_version="14",
    )
    assert client.balance().account_number == "0001112223334"


def test_a_refused_loopback_port_is_still_a_transport_error(tmp_path: Path) -> None:
    """The guard must not hide an ordinary refused connection to 127.0.0.1."""
    client = TejaratClient(
        lambda: ("user", "pass"),
        base_url="http://127.0.0.1:1/api/",
        device_id_path=tmp_path / "device-id",
        session_path=tmp_path / "session.json",
        device_type="TestMaker TestModel",
        os_version="14",
    )
    with pytest.raises(TransportError):
        client.balance()


def test_no_test_builds_a_client_that_would_use_the_default_url() -> None:
    """Every TejaratClient in the test suite names a base_url (a static check).

    A TejaratClient built without ``base_url`` would send its DeviceId and
    login to the bank when the guard is not in place.
    """
    import ast
    from pathlib import Path

    tests = Path(__file__).resolve().parent
    careless = []
    for path in sorted(tests.glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("TejaratClient"):
                if not any(keyword.arg == "base_url" for keyword in node.keywords):
                    careless.append(f"{path.name}:{node.lineno}")
    assert careless == []
