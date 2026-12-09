"""The token and the password must not escape through an error, a repr or a file."""

from __future__ import annotations

import base64
import json
import stat
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tejaratapi import LoginResult, TejaratClient, TejaratError, TransportError

from .mockbank import MockBank

# Distinctive markers: if one of them shows up anywhere, it is a leak.
TOKEN_MARKER = "PASSWORD-MUST-NOT-LEAK-7f3a"


def _b64url(data: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def _jwt(lifetime: int = 1800) -> str:
    """A well-formed, unverified JWT carrying the token marker as its signature."""
    now = int(time.time())
    return ".".join(
        (
            _b64url({"alg": "RS256"}),
            _b64url({"iat": now, "exp": now + lifetime}),
            "TOKEN-MUST-NOT-LEAK-9c1e",
        )
    )


def _login_with(token: str) -> LoginResult:
    """A LoginResult around ``token`` that is valid for the next 30 minutes."""
    now = time.time()
    return LoginResult(token=token, username="customer-1", obtained_at=now, expires_at=now + 1800)


@pytest.fixture
def bank() -> Iterator[MockBank]:
    with MockBank() as server:
        yield server


def make(bank: MockBank, tmp_path: Path, password: str = TOKEN_MARKER) -> TejaratClient:
    return TejaratClient(
        lambda: ("customer-1", password),
        base_url=bank.url,
        device_id_path=tmp_path / "device-id",
        session_path=tmp_path / "session.json",
        device_type="TestMaker TestModel",
        os_version="14",
    )


def _visible(exc: BaseException) -> str:
    """Everything a caller can reach without the private attributes."""
    parts = [str(exc), repr(exc)]
    for arg in exc.args:
        parts.append(repr(arg))
    cause = exc.__cause__
    while cause is not None:
        parts += [str(cause), repr(cause)]
        cause = cause.__cause__
    context = exc.__context__
    while context is not None:
        parts += [str(context), repr(context)]
        context = context.__context__
    return "\n".join(parts)


def _fail(bank: MockBank, tmp_path: Path, action: object, **faults: object) -> TejaratError:
    client = make(bank, tmp_path)
    for name, value in faults.items():
        setattr(bank.faults, name, value)
    with pytest.raises(TejaratError) as info:
        action(client)  # type: ignore[operator]
    return info.value


FAILURES = {
    "exchange down": (lambda c: c.balance(), {"exchange_status": 503}),
    "login rejected": (lambda c: c.balance(), {"login_status": 500}),
    "login 401": (lambda c: c.balance(), {"login_status": 401}),
    "balance rejected": (lambda c: c.balance(), {"authenticated_result_status": 1}),
    "second 401": (lambda c: c.balance(), {"fail_authenticated": {401: 2}}),
    "no result field": (lambda c: c.balance(), {"omit_result": True}),
    "non-json body": (lambda c: c.balance(), {"non_json_body": True}),
    "redirect": (lambda c: c.balance(), {"redirect_to": "http://127.0.0.1:1/elsewhere"}),
    "statement rejected": (lambda c: c.transactions(), {"authenticated_result_status": 1}),
}


@pytest.mark.parametrize("label", sorted(FAILURES))
def test_the_password_is_not_in_any_error(bank: MockBank, tmp_path: Path, label: str) -> None:
    action, faults = FAILURES[label]
    error = _fail(bank, tmp_path, action, **faults)
    assert TOKEN_MARKER not in _visible(error), label


def test_the_token_is_not_in_the_error_after_a_401(bank: MockBank, tmp_path: Path) -> None:
    """The 401 path holds a real token; the error it raises must not carry it."""
    client = make(bank, tmp_path)
    login = client.login()
    bank.faults.fail_authenticated[401] = 2
    with pytest.raises(TejaratError) as info:
        client.balance()
    assert login.token not in _visible(info.value)
    assert "TOKEN-MUST-NOT-LEAK-9c1e" not in _visible(info.value)
    assert "Basic " not in _visible(info.value)


def test_the_token_is_not_in_the_error_of_a_refused_redirect(
    bank: MockBank, tmp_path: Path
) -> None:
    """A redirect is answered with the Authorization header already sent."""
    client = make(bank, tmp_path)
    login = client.login()
    bank.faults.redirect_to = "http://127.0.0.1:1/steal"
    with pytest.raises(TejaratError) as info:
        client.balance()
    assert login.token not in _visible(info.value)


def test_a_transport_error_does_not_carry_the_token(tmp_path: Path) -> None:
    """A connection that fails while the real token is in the request headers."""
    token = _jwt()
    client = TejaratClient(
        lambda: ("customer-1", TOKEN_MARKER),
        base_url="http://127.0.0.1:1/api/",  # nothing listens here: the connect is refused
        device_id_path=tmp_path / "device-id",
        session_path=tmp_path / "session.json",
        device_type="TestMaker TestModel",
        os_version="14",
    )
    login = _login_with(token)
    with pytest.raises(TransportError) as info:
        client._call("account/source-balance", {"accountNumber": "1"}, login)
    visible = _visible(info.value)
    assert token not in visible
    assert "Basic " not in visible


def test_no_repr_contains_the_token_or_the_password(bank: MockBank, tmp_path: Path) -> None:
    client = make(bank, tmp_path)
    login = client.login()
    for obj in (login, login.accounts[0], client, client.balance(), client.transactions()):
        text = repr(obj)
        assert login.token not in text
        assert TOKEN_MARKER not in text
    assert TOKEN_MARKER not in repr(client)


def test_the_client_object_does_not_keep_the_password(bank: MockBank, tmp_path: Path) -> None:
    """After a login, the password must not be found anywhere on the instance."""
    client = make(bank, tmp_path)
    client.login()
    assert TOKEN_MARKER not in repr(vars(client))
    for value in vars(client).values():
        assert TOKEN_MARKER not in repr(value)


def test_the_mock_bank_request_log_holds_no_plaintext_password(
    bank: MockBank, tmp_path: Path
) -> None:
    """The mock sees what the bank sees: the password only as RSA ciphertext."""
    client = make(bank, tmp_path)
    client.login()
    body = bank.requests_for("authentication/login")[0]["body"]
    assert TOKEN_MARKER not in json.dumps(body)
    assert TOKEN_MARKER not in repr(bank.requests)


def test_state_files_hold_no_password(bank: MockBank, tmp_path: Path) -> None:
    client = make(bank, tmp_path)
    login = client.login()
    device = (tmp_path / "device-id").read_text()
    session = (tmp_path / "session.json").read_text()
    assert TOKEN_MARKER not in device
    assert TOKEN_MARKER not in session
    assert login.token in session  # the token is the one thing the session file is for


def test_state_files_are_owner_only_even_with_a_permissive_umask(
    bank: MockBank, tmp_path: Path
) -> None:
    """A umask of 0 must not leave the token readable by the group or others."""
    old = __import__("os").umask(0)
    try:
        client = make(bank, tmp_path)
        client.login()
    finally:
        __import__("os").umask(old)
    for name in ("device-id", "session.json"):
        mode = stat.S_IMODE((tmp_path / name).stat().st_mode)
        assert mode & 0o077 == 0, f"{name}: {mode:04o}"


def test_the_lock_file_is_owner_only_with_a_permissive_umask(tmp_path: Path) -> None:
    import os

    from tejaratapi.storage import FileLock

    old = os.umask(0)
    try:
        with FileLock(tmp_path / "session.json"):
            mode = stat.S_IMODE((tmp_path / "session.json.lock").stat().st_mode)
    finally:
        os.umask(old)
    assert mode & 0o077 == 0, f"{mode:04o}"


def test_no_temporary_file_is_left_behind_with_a_loose_mode(bank: MockBank, tmp_path: Path) -> None:
    client = make(bank, tmp_path)
    client.login()
    client.logout()
    client.login()
    names = sorted(path.name for path in tmp_path.iterdir())
    assert [name for name in names if name.endswith(".tmp")] == []


def test_the_jwt_helper_builds_a_token_with_the_marker() -> None:
    """Guard for this file: the markers the other tests look for really are there."""
    assert "TOKEN-MUST-NOT-LEAK-9c1e" in _jwt()
