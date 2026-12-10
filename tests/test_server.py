"""Tests for the local HTTP server (tejaratapi.server)."""

from __future__ import annotations

import http.client
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tejaratapi import ConfigurationError, TejaratClient
from tejaratapi.server import make_server

from .mockbank import MockBank

TOKEN = "server-secret"


@pytest.fixture
def bank() -> Iterator[MockBank]:
    with MockBank() as server:
        yield server


@pytest.fixture
def state(tmp_path: Path) -> dict[str, Path]:
    return {"device_id": tmp_path / "device-id", "session": tmp_path / "session.json"}


class RunningServer:
    def __init__(self, client: TejaratClient, token: str | None = None) -> None:
        self.server = make_server(client, "127.0.0.1", 0, token=token)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    def get(
        self, path: str, headers: dict[str, str] | None = None
    ) -> tuple[int, dict[str, object]]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            body = json.loads(response.read())
            return response.status, body
        finally:
            connection.close()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def running(bank: MockBank, state: dict[str, Path]) -> Iterator[RunningServer]:
    client = TejaratClient(
        lambda: ("customer-1", "s3cret-pass"),
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
        device_type="TestMaker TestModel",
        os_version="14",
    )
    server = RunningServer(client)
    yield server
    server.close()


def test_balance_endpoint(running: RunningServer) -> None:
    status, body = running.get("/balance")
    assert status == 200
    assert body["accountNumber"] == "0001112223334"
    assert body["balance"] == 1250000
    assert body["availableBalance"] == 1200000


def test_transactions_endpoint_defaults(running: RunningServer, bank: MockBank) -> None:
    status, body = running.get("/transactions")
    assert status == 200
    assert body["accountNumber"] == "0001112223334"
    assert len(body["transactions"]) == 1
    assert bank.requests_for("transaction/account")[0]["body"] == {
        "accountNumber": "0001112223334",
        "enablePaging": True,
        "pageSize": 10,
        "pageNumber": 0,
        "filterType": 0,
    }


def test_transactions_endpoint_paging(running: RunningServer, bank: MockBank) -> None:
    status, _ = running.get("/transactions?page_size=25&page=2&filter_type=1")
    assert status == 200
    body = bank.requests_for("transaction/account")[0]["body"]
    assert (body["pageSize"], body["pageNumber"], body["filterType"]) == (25, 2, 1)


@pytest.mark.parametrize(
    "query",
    [
        "page_size=abc",
        "page_size=0",
        "page=-1",
        "filter_type=x",
        "unknown=1",
        "page=1&page=2",
    ],
)
def test_bad_query_is_a_400(running: RunningServer, query: str) -> None:
    status, body = running.get(f"/transactions?{query}")
    assert status == 400
    assert body["error"]["type"] == "bad_request"


def test_unknown_path_is_a_404(running: RunningServer) -> None:
    status, body = running.get("/nope")
    assert status == 404
    assert body["error"]["type"] == "not_found"


def test_healthz_makes_no_bank_call(running: RunningServer, bank: MockBank) -> None:
    status, body = running.get("/healthz")
    assert status == 200
    assert body == {"status": "ok"}
    assert bank.requests == []


def test_many_requests_log_in_once(running: RunningServer, bank: MockBank) -> None:
    for _ in range(6):
        assert running.get("/balance")[0] == 200
        assert running.get("/transactions")[0] == 200
    assert len(bank.requests_for("authentication/login")) == 1
    assert len(bank.requests_for("authentication/exchange")) == 1


def test_a_401_from_the_bank_is_transparent_to_the_caller(
    running: RunningServer, bank: MockBank
) -> None:
    running.get("/balance")
    bank.faults.fail_authenticated[401] = 1
    status, body = running.get("/balance")
    assert status == 200
    assert body["balance"] == 1250000
    assert len(bank.requests_for("authentication/login")) == 2


def test_bank_error_becomes_a_502(running: RunningServer, bank: MockBank) -> None:
    bank.faults.authenticated_result_status = 1
    status, body = running.get("/balance")
    assert status == 502
    assert body["error"]["type"] == "api"
    assert "CALL_REJECTED" in body["error"]["message"]


def test_unreachable_bank_becomes_a_504(state: dict[str, Path]) -> None:
    client = TejaratClient(
        lambda: ("customer-1", "s3cret-pass"),
        base_url="http://127.0.0.1:1/api/",
        device_id_path=state["device_id"],
        session_path=state["session"],
    )
    server = RunningServer(client)
    try:
        status, body = server.get("/balance")
        assert status == 504
        assert body["error"]["type"] == "transport"
    finally:
        server.close()


def test_responses_are_not_cacheable(running: RunningServer) -> None:
    connection = http.client.HTTPConnection("127.0.0.1", running.port, timeout=10)
    try:
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        response.read()
        assert response.getheader("Cache-Control") == "no-store"
        assert response.getheader("Content-Type") == "application/json; charset=utf-8"
    finally:
        connection.close()


def test_token_is_required_when_set(bank: MockBank, state: dict[str, Path]) -> None:
    client = TejaratClient(
        lambda: ("customer-1", "s3cret-pass"),
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
    )
    server = RunningServer(client, token=TOKEN)
    try:
        assert server.get("/balance")[0] == 401
        assert server.get("/balance", {"Authorization": "Bearer wrong"})[0] == 401
        assert server.get("/healthz", {"Authorization": "Bearer wrong"})[0] == 401
        status, body = server.get("/balance", {"Authorization": f"Bearer {TOKEN}"})
        assert status == 200
        assert body["balance"] == 1250000
    finally:
        server.close()


def test_non_loopback_host_without_a_token_is_refused(state: dict[str, Path]) -> None:
    client = TejaratClient(
        lambda: ("customer-1", "s3cret-pass"),
        base_url="http://127.0.0.1:1/api/",
        device_id_path=state["device_id"],
        session_path=state["session"],
    )
    with pytest.raises(ConfigurationError):
        make_server(client, "0.0.0.0", 0)
    make_server(client, "0.0.0.0", 0, token=TOKEN).server_close()


class _ClosingWriter:
    """The response stream of a caller that went away before the answer arrived."""

    def __init__(self) -> None:
        self.attempts = 0
        self.closed = False

    def write(self, data: bytes) -> None:
        self.attempts += 1
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def writable(self) -> bool:
        return True


class _Request:
    """Just enough of a socket for the handler to read one GET request."""

    def __init__(self, writer: _ClosingWriter) -> None:
        self.writer = writer

    def makefile(self, mode: str, *args: object) -> object:
        import io

        if "r" in mode:
            return io.BytesIO(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
        return self.writer

    def sendall(self, data: bytes) -> None:
        raise BrokenPipeError(32, "Broken pipe")

    def close(self) -> None:
        return None

    def settimeout(self, value: object) -> None:
        return None


def test_a_caller_that_disconnects_does_not_break_the_server(
    running: RunningServer, capsys: pytest.CaptureFixture[str]
) -> None:
    """Writing the answer to a closed socket is routine, not an error to log."""
    handler_class = running.server.RequestHandlerClass

    class Buffered(handler_class):  # type: ignore[misc, valid-type]
        """Same handler, but with a response stream the test can watch."""

        def setup(self) -> None:
            super().setup()
            self.wfile = self.request.writer

    writer = _ClosingWriter()
    Buffered(_Request(writer), ("127.0.0.1", 40000), running.server)
    err = capsys.readouterr().err
    assert writer.attempts == 1, "the handler must have tried to write the answer"
    assert "Broken pipe" not in err
    assert "Traceback" not in err
    # The server still answers the next caller.
    assert running.get("/healthz") == (200, {"status": "ok"})


def test_simultaneous_callers_are_sent_to_the_bank_one_at_a_time(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """The bank refuses identical requests that arrive together (seen live on 2026-12-10).

    The server must not send two at once, so a burst of callers all get an answer.
    """
    import threading as threads

    inside = threads.Semaphore(0)
    overlap: list[int] = []
    guard = threads.Lock()
    active = [0]
    original = bank.balance

    def slow_balance(body: dict[str, object]) -> dict[str, object]:
        with guard:
            active[0] += 1
            overlap.append(active[0])
        inside.release()
        try:
            time.sleep(0.05)
            return original(body)
        finally:
            with guard:
                active[0] -= 1

    bank.balance = slow_balance  # type: ignore[method-assign]
    client = TejaratClient(
        lambda: ("customer-1", "s3cret-pass"),
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
        device_type="TestMaker TestModel",
        os_version="14",
    )
    server = RunningServer(client)
    try:
        server.get("/balance")  # warm up: the one login
        overlap.clear()
        codes: list[int] = []
        start = threads.Barrier(8)

        def call() -> None:
            start.wait(timeout=10)
            codes.append(server.get("/balance")[0])

        workers = [threads.Thread(target=call) for _ in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)
        assert codes == [200] * 8
        assert max(overlap) == 1, "two calls were inside the bank call at the same time"
    finally:
        server.close()
