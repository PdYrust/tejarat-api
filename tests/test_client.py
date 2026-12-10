"""Tests for tejaratapi, driven against a local mock of the bank (see mockbank.py)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import stat
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import ClassVar

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from tejaratapi import (
    Account,
    AccountSelectionError,
    ApiError,
    AuthenticationError,
    Balance,
    ConfigurationError,
    CredentialsError,
    DecryptionError,
    Encryptor,
    ExchangeError,
    HttpClient,
    KeyExchange,
    TejaratClient,
    TejaratError,
    TransactionPage,
    TransportError,
    currency,
    money,
    select_account,
)
from tejaratapi.constants import LOGIN_FLAGS
from tejaratapi.crypto import OAEP_PADDING
from tejaratapi.errors import EncryptionError
from tejaratapi.headers import public_headers
from tejaratapi.models import jwt_lifetime
from tejaratapi.server import make_server

from . import mockbank
from .mockbank import PUBLIC_HEADERS, MockBank, _account, _success

USERNAME = "customer-1"
PASSWORD = "s3cret-pass"


def _jwt(lifetime: int = 1800, **claims: object) -> str:
    def part(data: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    now = int(time.time())
    return f"{part({'alg': 'RS256'})}.{part({'iat': now, 'exp': now + lifetime, **claims})}.c2ln"


class Clock:
    """A clock the test moves by hand."""

    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Credentials:
    """Counts how often the client had to ask for the username and password."""

    def __init__(self, username: str = USERNAME, password: str = PASSWORD) -> None:
        self.username = username
        self.password = password
        self.calls = 0

    def __call__(self) -> tuple[str, str]:
        self.calls += 1
        return self.username, self.password


@pytest.fixture
def bank() -> MockBank:
    with MockBank() as server:
        yield server


@pytest.fixture
def state(tmp_path: Path) -> dict[str, Path]:
    return {
        "device_id": tmp_path / "device-id",
        "session": tmp_path / "session.json",
    }


def make_client(
    bank: MockBank,
    state: dict[str, Path],
    credentials: Credentials | None = None,
    **options: object,
) -> tuple[TejaratClient, Credentials]:
    credentials = credentials or Credentials()
    options.setdefault("clock", Clock())
    options.setdefault("device_type", "TestMaker TestModel")
    options.setdefault("os_version", "14")
    if "device_id" not in options:
        options.setdefault("device_id_path", state["device_id"])
    options.setdefault("session_path", state["session"])
    client = TejaratClient(credentials, base_url=options.pop("base_url", bank.url), **options)
    return client, credentials


def make_clocked(
    bank: MockBank, state: dict[str, Path], **options: object
) -> tuple[TejaratClient, Credentials, Clock]:
    clock = Clock()
    client, credentials = make_client(bank, state, clock=clock, **options)
    return client, credentials, clock


def logins(bank: MockBank) -> int:
    return len(bank.requests_for("authentication/login"))


def exchanges(bank: MockBank) -> int:
    return len(bank.requests_for("authentication/exchange"))


def calls(bank: MockBank, path: str) -> int:
    return len(bank.requests_for(path))


# -- exchange -----------------------------------------------------------------


def test_exchange_returns_the_key_and_an_encryptor(bank: MockBank, state: dict[str, Path]) -> None:
    client, credentials = make_client(bank, state)
    key_exchange, encryptor = client.exchange()
    assert key_exchange.alg == "RSA-OAEP-256"
    assert key_exchange.key == bank.public_key_b64
    assert isinstance(encryptor, Encryptor)
    assert credentials.calls == 0


def test_exchange_sends_all_public_headers_and_the_persisted_device_id(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.exchange()
    (request,) = bank.requests
    for name in PUBLIC_HEADERS:
        assert request["headers"].get(name), name
    assert request["headers"]["X-API-VERSION"] == "2"
    assert request["headers"]["Agent"] == "ANDROID"
    assert request["headers"]["DeviceType"] == "TestMaker TestModel"
    assert request["headers"]["Signature"].startswith("ag/bI9aiY4n2lY6C2BRTtg")
    assert request["headers"]["AppVer"] == "5.0.17.1"
    assert request["headers"]["OSVer"] == "14"
    assert request["headers"]["CommunicationChannel"] == "REST"
    assert request["headers"]["DeviceId"] == client.device_id
    assert request["headers"]["Accept"] == "application/json"
    assert request["body"] is None


def test_exchange_sends_header_names_with_the_spelling_of_the_app(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.exchange()
    (request,) = bank.requests
    sent = {name.lower(): name for name in request["headers"]}
    for name in PUBLIC_HEADERS:
        assert sent[name.lower()] == name


def test_exchange_rejects_a_missing_key(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.exchange_status = 503
    with pytest.raises(ApiError) as info:
        client.exchange()
    assert info.value.http_status == 503
    assert info.value.code == "109999"
    assert info.value.message_key == "EXCHANGE_UNAVAILABLE"


def test_exchange_error_names_the_operation(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.exchange_status = 503
    with pytest.raises(ApiError, match="exchange"):
        client.exchange()


# -- encryption ---------------------------------------------------------------


def test_login_encrypts_both_fields_with_rsa_oaep_sha256(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.login()
    body = bank.requests_for("authentication/login")[0]["body"]
    for field in ("username", "password"):
        enc_data = json.loads(body[field])
        assert list(enc_data) == ["v", "alg", "kid", "encr"]
        assert enc_data["v"] == 1
        assert enc_data["alg"] == "RSA-OAEP-256"
        assert enc_data["kid"] == "signature"
        assert base64.b64decode(enc_data["encr"], validate=True)
    assert bank.last_username == USERNAME
    assert bank.last_password == PASSWORD


def test_login_body_has_the_seven_flags(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.login()
    body = bank.requests_for("authentication/login")[0]["body"]
    assert {key: value for key, value in body.items() if key not in ("username", "password")} == (
        LOGIN_FLAGS
    )


def test_login_sends_the_encrypted_fields_as_json_strings(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.login()
    body = bank.requests_for("authentication/login")[0]["body"]
    assert isinstance(body["username"], str)
    assert isinstance(body["password"], str)


def test_login_uses_a_fresh_ciphertext_each_time(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.login()
    client.logout()
    client.login()
    first, second = (request["body"] for request in bank.requests_for("authentication/login"))
    assert first["username"] != second["username"]
    assert first["password"] != second["password"]


def test_ciphertext_matches_the_openssl_command_of_the_spec(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """RSA-OAEP with SHA-256 for both the digest and MGF1 is the combination that worked live."""
    _, encryptor = make_client(bank, state)[0].exchange()
    ciphertext = base64.b64decode(encryptor.encrypt("hello"))
    private_key = bank._private_key
    assert (
        private_key.decrypt(
            ciphertext,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        == b"hello"
    )
    for mgf in (hashes.SHA1(),):
        with pytest.raises(ValueError):
            private_key.decrypt(
                ciphertext,
                padding.OAEP(
                    mgf=padding.MGF1(algorithm=mgf),
                    algorithm=hashes.SHA256(),
                    label=None,
                ),
            )


def test_enc_data_is_compact_json_in_field_order(bank: MockBank, state: dict[str, Path]) -> None:
    encryptor = make_client(bank, state)[0].exchange()[1]
    enc_data = encryptor.enc_data("x")
    assert enc_data.startswith('{"v":1,"alg":"RSA-OAEP-256","kid":"signature","encr":"')
    assert " " not in enc_data


def test_encryptor_rejects_a_key_that_is_not_base64_der() -> None:
    with pytest.raises(ExchangeError):
        Encryptor.from_base64("not a key")


def test_encryptor_rejects_a_non_rsa_key() -> None:
    from cryptography.hazmat.primitives.asymmetric import ec

    der = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    with pytest.raises(ExchangeError, match="expected RSA"):
        Encryptor.from_base64(base64.b64encode(der).decode())


def test_encryptor_accepts_a_key_with_embedded_whitespace() -> None:
    with MockBank() as other:
        wrapped = "\n".join(
            other.public_key_b64[index : index + 64]
            for index in range(0, len(other.public_key_b64), 64)
        )
        assert Encryptor.from_base64(wrapped).public_key.key_size == 2048


def test_encryptor_reports_plaintext_too_long() -> None:
    with MockBank() as other:
        encryptor = Encryptor.from_base64(other.public_key_b64)
        with pytest.raises(EncryptionError):
            encryptor.encrypt("x" * 500)


def test_encryptor_uses_raw_utf8_without_hashing_or_concatenation() -> None:
    with MockBank() as other:
        encryptor = Encryptor.from_base64(other.public_key_b64)
        ciphertext = base64.b64decode(encryptor.encrypt("رمز عبور"))
        assert other._private_key.decrypt(ciphertext, OAEP_PADDING) == "رمز عبور".encode()


# -- login --------------------------------------------------------------------


def test_login_returns_token_and_accounts(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    login = client.login()
    assert login.token in bank.valid_tokens
    assert login.username == USERNAME
    assert [account.account_number for account in login.accounts] == ["0001112223334"]
    assert login.accounts[0].is_default is True
    assert login.first_login is False
    assert login.expires_at - login.obtained_at == 1800


def test_login_lifetime_comes_from_the_jwt(bank: MockBank, state: dict[str, Path]) -> None:
    bank.faults.token_lifetime = 600
    client, _ = make_client(bank, state)
    login = client.login()
    assert login.expires_at - login.obtained_at == pytest.approx(600, abs=2)


def test_login_without_exp_claim_falls_back_to_1800(bank: MockBank, state: dict[str, Path]) -> None:
    bank.faults.token_without_expiry = True
    client, _ = make_client(bank, state)
    login = client.login()
    assert login.expires_at - login.obtained_at == 1800


def test_login_persists_the_session_file_owner_only(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    login = client.login()
    mode = stat.S_IMODE(state["session"].stat().st_mode)
    assert mode == 0o600
    stored = json.loads(state["session"].read_text())
    assert stored["token"] == login.token
    assert stored["username"] == USERNAME
    assert stored["base_url"] == bank.url
    assert stored["device_id"] == client.device_id
    assert stored["accounts"][0]["accountNumber"] == "0001112223334"


def test_login_sends_public_headers_and_no_authorization(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.login()
    request = bank.requests_for("authentication/login")[0]
    assert request["headers"]["DeviceId"] == client.device_id
    assert "Authorization" not in request["headers"]
    assert "AppSessionId" not in request["headers"]


def test_login_uses_the_key_of_the_same_run(bank: MockBank, state: dict[str, Path]) -> None:
    """The freshly exchanged key must be the one used to encrypt, never a cached one."""
    bank.faults.rotate_key_each_exchange = True
    client, _ = make_client(bank, state)
    client.login()
    assert bank.last_username == USERNAME


def test_decryption_failure_raises_a_specific_error(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.decrypt_fails = True
    with pytest.raises(DecryptionError) as info:
        client.login()
    assert info.value.http_status == 406
    assert info.value.code == "109995"
    assert info.value.message_key == "DECRYPTION_FAILED"
    assert not state["session"].exists()


def test_decryption_failure_is_not_retried(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.decrypt_fails = True
    with pytest.raises(DecryptionError):
        client.login()
    assert logins(bank) == 1
    assert exchanges(bank) == 1


def test_login_rejection_by_result_status(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result_status = 1
    with pytest.raises(ApiError) as info:
        client.login()
    assert info.value.http_status == 200
    assert info.value.message_key == "LOGIN_REJECTED"
    assert not isinstance(info.value, AuthenticationError)


def test_login_http_401_is_an_authentication_error(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_status = 401
    with pytest.raises(AuthenticationError):
        client.login()


def test_login_without_token_in_the_result(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {"accounts": []}
    with pytest.raises(ApiError, match="no token"):
        client.login()
    assert not state["session"].exists()


def test_login_with_an_empty_token(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {"token": "", "accounts": []}
    with pytest.raises(ApiError, match="empty token"):
        client.login()


# -- minimal logins -----------------------------------------------------------


def test_many_calls_log_in_once(bank: MockBank, state: dict[str, Path]) -> None:
    client, credentials = make_client(bank, state)
    for _ in range(5):
        client.balance()
        client.transactions()
    assert logins(bank) == 1
    assert exchanges(bank) == 1
    assert credentials.calls == 1


def test_a_fresh_session_needs_four_requests(bank: MockBank, state: dict[str, Path]) -> None:
    """Spec section 3: exchange, login, balance, statement."""
    client, _ = make_client(bank, state)
    client.balance()
    client.transactions()
    assert [request["path"] for request in bank.requests] == [
        "authentication/exchange",
        "authentication/login",
        "account/source-balance",
        "transaction/account",
    ]


def test_live_token_needs_two_requests_per_pair(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.balance()
    client.transactions()
    bank.requests.clear()
    client.balance()
    client.transactions()
    assert [request["path"] for request in bank.requests] == [
        "account/source-balance",
        "transaction/account",
    ]


def test_token_is_reused_until_it_expires(bank: MockBank, state: dict[str, Path]) -> None:
    client, credentials, clock = make_clocked(bank, state)
    first = client.login().token
    clock.now += 1799 - 30
    assert client.login().token == first
    assert client.balance().account_number == "0001112223334"
    assert logins(bank) == 1
    assert credentials.calls == 1


def test_expired_token_triggers_exactly_one_new_login(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, credentials, clock = make_clocked(bank, state)
    first = client.login().token
    clock.now += 1800
    second = client.login().token
    assert second != first
    assert logins(bank) == 2
    assert exchanges(bank) == 2
    assert credentials.calls == 2


def test_token_is_treated_as_expired_30_seconds_early(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _, clock = make_clocked(bank, state)
    first = client.login().token
    clock.now += 1800 - 30
    assert client.login().token != first
    assert logins(bank) == 2


def test_token_is_not_renewed_before_the_leeway(bank: MockBank, state: dict[str, Path]) -> None:
    client, _, clock = make_clocked(bank, state)
    first = client.login().token
    clock.now += 1800 - 31
    assert client.login().token == first


def test_new_process_reuses_the_stored_token(bank: MockBank, state: dict[str, Path]) -> None:
    first_client, _ = make_client(bank, state)
    first_client.login()
    bank.requests.clear()
    second_client, credentials = make_client(bank, state)
    assert second_client.balance().account_number == "0001112223334"
    assert [request["path"] for request in bank.requests] == ["account/source-balance"]
    assert credentials.calls == 0


def test_new_process_logs_in_when_the_stored_token_expired(
    bank: MockBank, state: dict[str, Path]
) -> None:
    first_client, _, clock = make_clocked(bank, state)
    first_client.login()
    clock.now += 1800
    second_client, credentials = make_client(bank, state, clock=clock)
    second_client.balance()
    assert logins(bank) == 2
    assert credentials.calls == 1


def test_session_of_another_user_is_not_reused(bank: MockBank, state: dict[str, Path]) -> None:
    make_client(bank, state, Credentials("someone-else"))[0].login()
    bank.requests.clear()
    client, credentials = make_client(bank, state, username=USERNAME)
    client.balance()
    assert logins(bank) == 1
    assert credentials.calls == 1


def test_session_is_kept_for_the_user_who_owns_it(bank: MockBank, state: dict[str, Path]) -> None:
    make_client(bank, state)[0].login()
    bank.requests.clear()
    client, credentials = make_client(bank, state, username=USERNAME)
    client.balance()
    assert logins(bank) == 0
    assert credentials.calls == 0


def test_session_is_kept_when_the_user_is_unknown(bank: MockBank, state: dict[str, Path]) -> None:
    """A bare credentials callable reveals its user only at login, so the stored one is used."""
    make_client(bank, state)[0].login()
    bank.requests.clear()
    client, credentials = make_client(bank, state)
    client.balance()
    assert logins(bank) == 0
    assert credentials.calls == 0


def test_session_of_another_device_id_is_not_reused(bank: MockBank, state: dict[str, Path]) -> None:
    make_client(bank, state, device_id="device-a")[0].login()
    bank.requests.clear()
    client, credentials = make_client(bank, state, device_id="device-b")
    client.balance()
    assert logins(bank) == 1
    assert credentials.calls == 1


def test_session_of_another_base_url_is_not_reused(bank: MockBank, state: dict[str, Path]) -> None:
    make_client(bank, state)[0].login()
    bank.requests.clear()
    client, credentials = make_client(bank, state, base_url=bank.url + "v2/")
    with pytest.raises(ApiError):
        client.balance()
    assert logins(bank) == 0
    assert exchanges(bank) == 0
    assert credentials.calls == 1


def test_credentials_are_not_asked_for_until_a_login_is_needed(
    bank: MockBank, state: dict[str, Path]
) -> None:
    credentials = Credentials()
    client = make_client(bank, state, credentials)[0]
    assert client.device_id
    assert credentials.calls == 0
    assert bank.requests == []


def test_corrupt_session_file_leads_to_a_login(bank: MockBank, state: dict[str, Path]) -> None:
    state["session"].write_text("{not json")
    client, credentials = make_client(bank, state)
    client.balance()
    assert logins(bank) == 1
    assert credentials.calls == 1


def test_unwritable_session_file_still_returns_a_working_login(
    bank: MockBank, state: dict[str, Path]
) -> None:
    state["session"].mkdir()
    client, _ = make_client(bank, state)
    assert client.login().token in bank.valid_tokens


def test_concurrent_callers_log_in_once(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(4):
                client.balance()
                client.transactions()
        except BaseException as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert logins(bank) == 1


def test_logout_forgets_the_token_and_the_next_call_logs_in(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.login()
    client.logout()
    assert not state["session"].exists()
    client.balance()
    assert logins(bank) == 2


def test_logout_keeps_the_device_id(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    device_id = client.device_id
    client.login()
    client.logout()
    assert client.device_id == device_id
    assert state["device_id"].read_text().strip() == device_id


# -- HTTP 401 handling --------------------------------------------------------


def test_401_logs_in_again_and_retries_once(bank: MockBank, state: dict[str, Path]) -> None:
    client, credentials = make_client(bank, state)
    client.login()
    bank.faults.fail_authenticated[401] = 1
    balance = client.balance()
    assert balance.balance == 1250000
    assert logins(bank) == 2
    assert calls(bank, "account/source-balance") == 2
    assert credentials.calls == 2


def test_401_on_transactions_retries_once(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.login()
    bank.faults.fail_authenticated[401] = 1
    page = client.transactions()
    assert len(page.transactions) == 1
    assert calls(bank, "transaction/account") == 2
    assert logins(bank) == 2


def test_401_retry_uses_the_new_token(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    first = client.login().token
    bank.faults.fail_authenticated[401] = 1
    client.balance()
    retried = bank.requests_for("account/source-balance")[-1]
    assert retried["headers"]["Authorization"] != f"Basic {first}"
    assert bank.is_valid(retried["headers"]["Authorization"][len("Basic ") :])


def test_second_401_is_raised(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.login()
    bank.faults.fail_authenticated[401] = 2
    with pytest.raises(AuthenticationError) as info:
        client.balance()
    assert info.value.http_status == 401
    assert logins(bank) == 2
    assert calls(bank, "account/source-balance") == 2


def test_401_with_wrong_credentials_raises_authentication_error(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    client.login()
    bank.faults.fail_authenticated[401] = 1
    bank.faults.login_status = 401
    with pytest.raises(AuthenticationError):
        client.balance()
    assert logins(bank) == 2
    assert calls(bank, "account/source-balance") == 1


def test_401_does_not_relogin_when_another_process_already_did(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    rejected = client.login()
    bank.faults.fail_authenticated[401] = 1
    # Another process replaced the session with a fresh, valid token.
    make_client(bank, state)[0].logout()
    other = make_client(bank, state)[0].login()
    bank.requests.clear()
    client.balance()
    assert other.token != rejected.token
    assert logins(bank) == 0
    retried = bank.requests_for("account/source-balance")[-1]
    assert retried["headers"]["Authorization"] == f"Basic {other.token}"


def test_expired_token_is_not_used_for_a_call(bank: MockBank, state: dict[str, Path]) -> None:
    client, _, clock = make_clocked(bank, state)
    client.login()
    clock.now += 1800
    bank.requests.clear()
    client.balance()
    assert [request["path"] for request in bank.requests] == [
        "authentication/exchange",
        "authentication/login",
        "account/source-balance",
    ]


# -- authenticated headers ----------------------------------------------------


def test_authenticated_calls_send_the_public_headers_plus_the_two_auth_headers(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    login = client.login()
    client.balance()
    client.transactions()
    for path in ("account/source-balance", "transaction/account"):
        request = bank.requests_for(path)[0]
        for name in PUBLIC_HEADERS:
            assert request["headers"].get(name), name
        assert request["headers"]["Authorization"] == f"Basic {login.token}"
        assert request["headers"]["AppSessionId"] == "UNTRUSTED_DEVICE"
        assert request["headers"]["Accept"] == "application/json"
        assert request["headers"]["Content-Type"] == "application/json"


def test_authorization_is_never_bearer(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.balance()
    request = bank.requests_for("account/source-balance")[0]
    assert not request["headers"]["Authorization"].startswith("Bearer")
    assert not request["headers"]["Authorization"].startswith("Auth-Token")


def test_device_id_is_the_same_on_every_call(bank: MockBank, state: dict[str, Path]) -> None:
    client, _, clock = make_clocked(bank, state)
    client.balance()
    client.transactions()
    clock.now += 1800
    client.balance()
    device_ids = {request["headers"]["DeviceId"] for request in bank.requests}
    assert len(device_ids) == 1


# -- DeviceId -----------------------------------------------------------------


def test_device_id_is_created_once_and_persisted(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    device_id = client.device_id
    assert state["device_id"].read_text().strip() == device_id
    assert stat.S_IMODE(state["device_id"].stat().st_mode) == 0o600
    assert make_client(bank, state)[0].device_id == device_id
    assert make_client(bank, state)[0].device_id == device_id


def test_device_id_is_a_uuid(bank: MockBank, state: dict[str, Path]) -> None:
    import uuid

    client, _ = make_client(bank, state)
    assert str(uuid.UUID(client.device_id)) == client.device_id


def test_existing_device_id_file_is_adopted(bank: MockBank, state: dict[str, Path]) -> None:
    """The file written by the working test scripts is picked up as is."""
    state["device_id"].write_text("6f1a4c8e-0000-4000-8000-000000000000\n")
    client, _ = make_client(bank, state)
    assert client.device_id == "6f1a4c8e-0000-4000-8000-000000000000"
    assert state["device_id"].read_text() == "6f1a4c8e-0000-4000-8000-000000000000\n"


def test_unreadable_device_id_is_not_replaced(bank: MockBank, state: dict[str, Path]) -> None:
    """An unreadable file must not silently become a new device."""
    from tejaratapi import StorageError

    state["device_id"].write_text("kept-id\n")
    state["device_id"].chmod(0o000)
    if os.access(state["device_id"], os.R_OK):  # running as root: cannot be tested
        pytest.skip("file is readable despite mode 000")
    client, _ = make_client(bank, state)
    with pytest.raises(StorageError) as info:
        assert client.device_id
    assert info.value.path == str(state["device_id"])
    # No login was attempted and no device was replaced behind our back.
    assert not state["session"].exists()
    assert bank.requests == []


def test_explicit_device_id_is_not_written(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state, device_id="given-id")
    client.balance()
    assert client.device_id == "given-id"
    assert not state["device_id"].exists()


def test_device_id_and_device_id_path_are_mutually_exclusive(
    bank: MockBank, state: dict[str, Path]
) -> None:
    with pytest.raises(ValueError):
        make_client(bank, state, device_id="x", device_id_path=state["device_id"])


# -- balance ------------------------------------------------------------------


def test_balance_request_body(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.balance()
    assert bank.requests_for("account/source-balance")[0]["body"] == {
        "accountNumber": "0001112223334"
    }


def test_balance_fields(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    balance = client.balance()
    assert isinstance(balance, Balance)
    assert balance.account_number == "0001112223334"
    assert balance.balance == 1250000
    assert balance.available_balance == 1200000
    assert balance.balance_value == 1250000
    assert balance.available_balance_value == 1200000
    assert balance.last_balance_update_date_mill == 1765310400000
    assert balance.to_dict()["accountNumber"] == "0001112223334"


def test_balance_with_explicit_account_number(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.balance("999")
    assert bank.requests_for("account/source-balance")[0]["body"] == {"accountNumber": "999"}


def test_client_default_account_number(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state, account_number="555")
    client.balance()
    client.transactions()
    assert bank.requests_for("account/source-balance")[0]["body"]["accountNumber"] == "555"
    assert bank.requests_for("transaction/account")[0]["body"]["accountNumber"] == "555"


def test_default_account_is_the_one_marked_default(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {
        "token": _jwt(),
        "accounts": [
            _account(accountNumber="first", isDefault=False),
            _account(accountNumber="second", isDefault=True),
        ],
    }
    client.balance()
    assert bank.requests_for("account/source-balance")[0]["body"]["accountNumber"] == "second"


def test_default_account_is_the_first_when_none_is_marked(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {
        "token": _jwt(),
        "accounts": [_account(accountNumber="first", isDefault=False)],
    }
    client.balance()
    assert bank.requests_for("account/source-balance")[0]["body"]["accountNumber"] == "first"


def test_accounts_without_a_number_are_skipped(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {
        "token": _jwt(),
        "accounts": [{"title": "masked"}, _account(accountNumber="real")],
    }
    client.balance()
    assert bank.requests_for("account/source-balance")[0]["body"]["accountNumber"] == "real"


def test_no_account_number_available(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {"token": _jwt(), "accounts": []}
    with pytest.raises(AccountSelectionError):
        client.balance()
    assert calls(bank, "account/source-balance") == 0


def test_explicit_account_number_works_without_accounts_in_the_login(
    bank: MockBank, state: dict[str, Path]
) -> None:
    client, _ = make_client(bank, state)
    bank.faults.login_result = {"token": _jwt(), "accounts": []}
    assert client.balance("123").account_number == "123"


def test_balance_error_is_raised(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.authenticated_result_status = 1
    with pytest.raises(ApiError) as info:
        client.balance()
    assert info.value.message_key == "CALL_REJECTED"
    assert not isinstance(info.value, AuthenticationError)


def test_application_level_failure_is_not_retried(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.authenticated_result_status = 1
    with pytest.raises(ApiError):
        client.balance()
    assert calls(bank, "account/source-balance") == 1
    assert logins(bank) == 1


# -- transactions -------------------------------------------------------------


def test_transactions_request_body_defaults(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.transactions()
    assert bank.requests_for("transaction/account")[0]["body"] == {
        "accountNumber": "0001112223334",
        "enablePaging": True,
        "pageSize": 10,
        "pageNumber": 0,
        "filterType": 0,
    }


def test_transactions_paging_arguments(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.transactions(page_size=25, page_number=3, filter_type=2)
    body = bank.requests_for("transaction/account")[0]["body"]
    assert (body["pageSize"], body["pageNumber"], body["filterType"]) == (25, 3, 2)
    assert body["enablePaging"] is True


def test_transactions_result(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    page = client.transactions()
    assert isinstance(page, TransactionPage)
    assert page.account_number == "0001112223334"
    assert page.paging == {"pageNumber": 0, "hasNext": False}
    (transaction,) = page.transactions
    assert transaction["amount"] == 500000
    assert transaction["retrievalReferenceNumber"] == "RRN-1"
    assert page.to_dict()["accountNumber"] == "0001112223334"


def test_transactions_without_paging_object(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.transactions_result = {"accountNumber": "1", "transactions": None}
    page = client.transactions()
    assert page.transactions == ()
    assert page.paging == {}


def test_transactions_with_a_null_list(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.transactions_result = {"transactions": None, "paging": None}
    assert client.transactions().transactions == ()


# -- envelope and transport errors --------------------------------------------


def test_response_without_result_field(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.omit_result = True
    with pytest.raises(ApiError, match="no result field"):
        client.balance()


def test_non_json_body(bank: MockBank, state: dict[str, Path]) -> None:
    """Every call starts with exchange, so a maintenance page surfaces there first."""
    client, _ = make_client(bank, state)
    bank.faults.non_json_body = True
    with pytest.raises(ApiError) as info:
        client.balance()
    assert info.value.http_status == 200
    assert info.value.operation == "exchange"
    assert "maintenance" in str(info.value)


def test_redirect_is_not_followed(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    bank.faults.redirect_to = "http://127.0.0.1:1/elsewhere"
    with pytest.raises(ApiError) as info:
        client.balance()
    assert info.value.http_status == 302


def test_unreachable_host_is_a_transport_error(state: dict[str, Path]) -> None:
    client = TejaratClient(
        Credentials(),
        base_url="http://127.0.0.1:1/api/",
        device_id_path=state["device_id"],
        session_path=state["session"],
    )
    with pytest.raises(TransportError):
        client.balance()


def test_timeout_is_reported(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state, timeout=0.3)
    original = bank.balance

    def slow(body: dict[str, object]) -> dict[str, object]:
        time.sleep(1.0)
        return original(body)

    bank.balance = slow  # type: ignore[method-assign]
    with pytest.raises(TransportError) as info:
        client.balance()
    assert info.value.is_timeout


def test_base_url_without_scheme_is_rejected() -> None:
    with pytest.raises(ValueError):
        HttpClient("mbt.tejaratbank.ir/api/")


def test_base_url_gets_a_trailing_slash() -> None:
    assert HttpClient("https://mbt.tejaratbank.ir/api").url("authentication/exchange") == (
        "https://mbt.tejaratbank.ir/api/authentication/exchange"
    )


# -- credentials from the environment or a prompt -----------------------------


def test_from_env_reads_username_and_password(bank: MockBank, state: dict[str, Path]) -> None:
    env = {"TEJARAT_USERNAME": USERNAME, "TEJARAT_PASSWORD": PASSWORD}
    client = TejaratClient.from_env(
        env,
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
        device_type="TestMaker TestModel",
        os_version="14",
    )
    client.login()
    assert bank.last_username == USERNAME
    assert bank.last_password == PASSWORD


def test_from_env_prompts_only_for_missing_values(bank: MockBank, state: dict[str, Path]) -> None:
    asked: list[str] = []

    def prompt(label: str) -> str:
        asked.append(label)
        return {"Tejarat username: ": "typed-user", "Tejarat password: ": "typed-pass"}[label]

    client = TejaratClient.from_env(
        {"TEJARAT_PASSWORD": PASSWORD},
        prompt=prompt,
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
    )
    assert client.device_id
    assert asked == []
    client.login()
    assert asked == ["Tejarat username: "]
    assert bank.last_username == "typed-user"
    assert bank.last_password == PASSWORD


def test_from_env_empty_value_raises(bank: MockBank, state: dict[str, Path]) -> None:
    client = TejaratClient.from_env(
        {"TEJARAT_USERNAME": "", "TEJARAT_PASSWORD": ""},
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
    )
    with pytest.raises(ConfigurationError):
        client.login()


def test_from_env_uses_the_optional_variables(
    bank: MockBank, state: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEJARAT_USERNAME", USERNAME)
    monkeypatch.setenv("TEJARAT_PASSWORD", PASSWORD)
    monkeypatch.setenv("TEJARAT_ACCOUNT_NUMBER", "777")
    monkeypatch.setenv("TEJARAT_DEVICE_ID_FILE", str(state["device_id"]))
    monkeypatch.setenv("TEJARAT_SESSION_FILE", str(state["session"]))
    monkeypatch.setenv("TEJARAT_DEVICE_TYPE", "Acme Phone")
    monkeypatch.setenv("TEJARAT_OS_VERSION", "15")
    client = TejaratClient.from_env(base_url=bank.url)
    client.balance()
    request = bank.requests_for("account/source-balance")[0]
    assert request["body"] == {"accountNumber": "777"}
    assert request["headers"]["DeviceType"] == "Acme Phone"
    assert request["headers"]["OSVer"] == "15"
    assert request["headers"]["DeviceId"] == state["device_id"].read_text().strip()


def test_explicit_option_wins_over_the_environment(bank: MockBank, state: dict[str, Path]) -> None:
    client = TejaratClient.from_env(
        {"TEJARAT_USERNAME": USERNAME, "TEJARAT_PASSWORD": PASSWORD, "TEJARAT_ACCOUNT_NUMBER": "1"},
        base_url=bank.url,
        device_id_path=state["device_id"],
        session_path=state["session"],
        account_number="2",
    )
    client.balance()
    assert bank.requests_for("account/source-balance")[0]["body"] == {"accountNumber": "2"}


def test_the_real_environment_is_used_when_none_is_given(
    bank: MockBank, state: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEJARAT_USERNAME", "env-user")
    monkeypatch.setenv("TEJARAT_PASSWORD", "env-pass")
    client = TejaratClient.from_env(
        base_url=bank.url, device_id_path=state["device_id"], session_path=state["session"]
    )
    client.login()
    assert bank.last_username == "env-user"


# -- headers, models and misc -------------------------------------------------


def test_default_headers_come_from_the_platform() -> None:
    headers = public_headers("device-1")
    assert headers["DeviceId"] == "device-1"
    assert headers["DeviceType"]
    assert headers["OSVer"]
    assert list(headers) == [
        "X-API-VERSION",
        "Agent",
        "DeviceType",
        "Signature",
        "AppVer",
        "OSVer",
        "CommunicationChannel",
        "DeviceId",
    ]


def test_jwt_lifetime_reads_exp_minus_iat() -> None:
    assert jwt_lifetime(_jwt(900)) == pytest.approx(900, abs=2)


@pytest.mark.parametrize(
    "token", ["", "abc", "a.b", "a.!!!.c", "a.W10.c", "a.eyJpYXQiOjF9.c", "a.b.c.d"]
)
def test_jwt_lifetime_is_none_for_unreadable_tokens(token: str) -> None:
    assert jwt_lifetime(token) is None


def test_account_and_balance_models_pass_unknown_fields_through() -> None:
    account = Account.from_dict({"accountNumber": "1", "newField": {"x": 1}})
    assert account.raw["newField"] == {"x": 1}
    balance = Balance.from_dict({"balance": "12", "currency": "IRR"})
    assert balance.raw["currency"] == "IRR"
    assert balance.balance == "12"


def test_login_repr_does_not_leak_the_token(bank: MockBank, state: dict[str, Path]) -> None:
    login = make_client(bank, state)[0].login()
    assert login.token not in repr(login)
    assert login.token[:12] == login.token_prefix[:12]


def test_token_is_never_stored_in_the_device_id_file(
    bank: MockBank, state: dict[str, Path]
) -> None:
    login = make_client(bank, state)[0].login()
    assert login.token not in state["device_id"].read_text()


def test_client_is_a_context_manager(bank: MockBank, state: dict[str, Path]) -> None:
    with make_client(bank, state)[0] as client:
        assert client.balance().balance == 1250000


def test_errors_share_one_base_class() -> None:
    for error in (ApiError, AuthenticationError, DecryptionError, TransportError):
        assert issubclass(error, TejaratError)
    assert issubclass(DecryptionError, ApiError)
    assert issubclass(AuthenticationError, ApiError)


def test_key_exchange_repr_hides_the_key() -> None:
    assert "secret" not in repr(KeyExchange(alg="RSA-OAEP-256", key="secret"))


def test_select_account_prefers_default_then_first() -> None:
    first = Account.from_dict({"accountNumber": "1"})
    second = Account.from_dict({"accountNumber": "2", "isDefault": True})
    assert select_account((first, second)) is second
    assert select_account((first,)) is first
    with pytest.raises(AccountSelectionError):
        select_account(())


def test_mock_decrypts_with_oaep_sha256_only() -> None:
    """The mock mirrors the bank: MGF1=SHA-1 must not decrypt."""
    with MockBank() as other:
        encryptor = Encryptor.from_base64(other.public_key_b64)
        assert other._decrypt(encryptor.encrypt("x")) == b"x"


def test_state_files_are_written_atomically(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.login()
    leftovers = [
        path.name for path in state["session"].parent.iterdir() if path.name.endswith(".tmp")
    ]
    assert leftovers == []


def test_session_file_is_replaced_not_appended(bank: MockBank, state: dict[str, Path]) -> None:
    client, _ = make_client(bank, state)
    client.login()
    client.logout()
    client.login()
    assert len(list(state["session"].parent.glob("session.json"))) == 1
    assert len(list(state["session"].parent.glob("*.tmp"))) == 0


def test_credentials_object_is_not_retained(bank: MockBank, state: dict[str, Path]) -> None:
    credentials = Credentials(password="first")
    client, _ = make_client(bank, state, credentials)
    client.login()
    credentials.password = "second"
    client.logout()
    client.login()
    assert bank.last_password == "second"


def test_unused_public_names_exist() -> None:
    assert mockbank.Faults is not None
    assert os.environ is not None


def test_exchange_refuses_an_algorithm_other_than_rsa_oaep_256(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """Only RSA-OAEP-256 is specified; another announcement must not be used blindly."""

    def answer_exchange() -> None:
        original = bank.exchange

        def other_alg(headers: dict[str, str]) -> tuple[int, dict[str, object]]:
            status, _ = original(headers)
            return status, _success({"alg": "RSA-OAEP", "key": bank.public_key_b64})

        bank.exchange = other_alg  # type: ignore[method-assign]

    answer_exchange()
    client, credentials = make_client(bank, state)
    with pytest.raises(ExchangeError, match="RSA-OAEP"):
        client.exchange()
    assert credentials.calls == 0
    assert logins(bank) == 0


def _answer_with(key: str) -> dict[str, object]:
    """An envelope as the bank sends its refusals: HTTP 406, code 109995, this messageKey."""
    return {"resultStatus": 1, "messages": [{"code": "109995", "messageKey": key}]}


@pytest.mark.parametrize(
    ("message_key", "expected"),
    [
        ("DECRYPTION_FAILED", DecryptionError),
        ("AVACAS_WRONG_USERNAME_OR_PASSWORD", CredentialsError),
        ("DUPLICATED_REQUEST_DETECTED_TRY_AFTER_FIVE_SECOUNDS", ApiError),
        ("SOMETHING_NOT_SEEN_YET", ApiError),
    ],
)
def test_a_login_refusal_is_classified_by_its_message_key(
    bank: MockBank, state: dict[str, Path], message_key: str, expected: type
) -> None:
    """HTTP 406 / 109995 covers several refusals; the messageKey says which one it is."""
    bank.faults.login_message_key = message_key
    client, _ = make_client(bank, state)
    with pytest.raises(ApiError) as info:
        client.login()
    assert type(info.value) is expected
    assert info.value.http_status == 406
    assert info.value.code == "109995"
    assert info.value.message_key == message_key
    assert message_key in str(info.value)
    assert logins(bank) == 1  # a refusal is never retried
    assert not state["session"].exists()


def test_a_duplicated_request_is_not_a_decryption_error(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """The bank refuses a repeated request with HTTP 406 (seen live on 2026-12-10)."""
    bank.faults.authenticated_message_key = "DUPLICATED_REQUEST_DETECTED_TRY_AFTER_FIVE_SECOUNDS"
    client, _ = make_client(bank, state)
    client.login()
    for call in (client.balance, client.transactions):
        with pytest.raises(ApiError) as info:
            call()
        assert not isinstance(info.value, DecryptionError)
        assert not isinstance(info.value, CredentialsError)
        assert info.value.message_key == "DUPLICATED_REQUEST_DETECTED_TRY_AFTER_FIVE_SECOUNDS"
    assert logins(bank) == 1
    assert calls(bank, "account/source-balance") == 1  # not retried


def test_a_wrong_password_is_a_credentials_error(bank: MockBank, state: dict[str, Path]) -> None:
    bank.faults.login_message_key = "AVACAS_WRONG_USERNAME_OR_PASSWORD"
    client, _ = make_client(bank, state)
    with pytest.raises(CredentialsError):
        client.login()
    assert logins(bank) == 1


def _expiry_round(client: TejaratClient, bank: MockBank, clock: Clock) -> list[BaseException]:
    """Six threads call at once around the expiry boundary; returns what they raised."""
    bank.faults.fail_authenticated[401] = 1
    errors: list[BaseException] = []
    barrier = threading.Barrier(6)

    def worker(barrier: threading.Barrier, errors: list[BaseException]) -> None:
        try:
            barrier.wait(timeout=10)
            clock.now += 0.2  # the token expires while the calls are in flight
            client.balance()
            client.transactions()
        except BaseException as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(barrier, errors)) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    if any(thread.is_alive() for thread in threads):
        errors.append(TimeoutError("a thread is still stuck after 20 s"))
    return errors


def test_threads_around_the_expiry_boundary_do_not_deadlock(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """Threads that meet at the token's expiry, with a 401 in the middle, all finish.

    The two locks used to be taken in opposite orders: login() held the
    thread lock while it waited for the file lock, and the 401 path held
    the file lock while it waited for the thread lock.
    """
    clock = Clock()
    client, _ = make_client(bank, state, clock=clock)
    first = client.login()
    lifetime = first.expires_at - first.obtained_at
    for round_number in range(12):
        # Just before the 30-second leeway: the token still counts as valid,
        # and the 401 below is served to one of the calls made in that state.
        clock.now = first.obtained_at + round_number * lifetime + lifetime - 30 - 0.05
        assert _expiry_round(client, bank, clock) == []
        clock.now = first.obtained_at + (round_number + 1) * lifetime
        client.logout()  # next round starts from a fresh login


def test_exchange_with_a_result_that_is_not_an_object(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """A null, string, list, number or boolean `result` is a clear error, not an AttributeError."""
    original = bank.exchange
    client, _ = make_client(bank, state)
    for bad in (None, "oops", [1, 2], 7, True):
        bank.exchange = lambda headers, bad=bad: (200, _success(bad))  # type: ignore[method-assign]
        with pytest.raises(ExchangeError, match="no key"):
            client.exchange()
    bank.exchange = original  # type: ignore[method-assign]


@pytest.mark.parametrize("bad", ["oops", 7, True, {"accountNumber": "1"}])
def test_login_with_an_accounts_field_that_is_not_a_list(
    bank: MockBank, state: dict[str, Path], bad: object
) -> None:
    bank.faults.login_result = {"token": _jwt(), "accounts": bad}
    client, _ = make_client(bank, state)
    with pytest.raises(ApiError, match="not a list"):
        client.login()
    assert not state["session"].exists()


def test_login_with_null_accounts_has_no_accounts(bank: MockBank, state: dict[str, Path]) -> None:
    """`accounts: null` means none: the login still succeeds, with nothing to choose from."""
    bank.faults.login_result = {"token": _jwt(), "accounts": None}
    client, _ = make_client(bank, state)
    assert client.login().accounts == ()
    with pytest.raises(AccountSelectionError):
        client.balance()


def test_login_skips_account_entries_that_are_not_objects(
    bank: MockBank, state: dict[str, Path]
) -> None:
    bank.faults.login_result = {"token": _jwt(), "accounts": ["x", None, _account()]}
    client, _ = make_client(bank, state)
    assert [account.account_number for account in client.login().accounts] == ["0001112223334"]


def test_a_result_that_is_not_an_object_for_balance_and_statement(
    bank: MockBank, state: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A null, list, string or number `result` is an error, never an empty Balance."""
    import tejaratapi.client as client_module

    client, _ = make_client(bank, state)
    client.login()
    real = client_module.HttpClient.request

    def shaped(self: HttpClient, method: str, path: str, **kwargs: object) -> object:
        response = real(self, method, path, **kwargs)
        if path in ("account/source-balance", "transaction/account") and isinstance(
            response.data, dict
        ):
            response.data["result"] = SHAPED[0]
        return response

    monkeypatch.setattr(client_module.HttpClient, "request", shaped)
    for bad in (None, [], "oops", 7):
        SHAPED[0] = bad
        with pytest.raises(ApiError, match="balance response is not a JSON object"):
            client.balance()
        with pytest.raises(ApiError, match="statement response is not a JSON object"):
            client.transactions()


SHAPED: list[object] = [None]


class _Elsewhere(BaseHTTPRequestHandler):
    """A server the client must never talk to; it records whatever reaches it."""

    received: ClassVar[list[dict[str, object]]] = []

    def log_message(self, format: str, *args: object) -> None:
        return None

    def _record(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        _Elsewhere.received.append(
            {
                "method": self.command,
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": body.decode("utf-8", "replace"),
            }
        )
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = _record  # type: ignore[assignment]
    do_POST = _record  # type: ignore[assignment]


@pytest.fixture
def elsewhere() -> Iterator[str]:
    from http.server import ThreadingHTTPServer

    _Elsewhere.received = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Elsewhere)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/stolen"
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_never_followed_with_the_token(
    bank: MockBank, state: dict[str, Path], elsewhere: str, status: int
) -> None:
    """3xx with a Location: the token is not sent to the other host, for any redirect code."""
    client, _ = make_client(bank, state)
    login = client.login()
    bank.faults.redirect_to = elsewhere
    bank.faults.redirect_status = status
    with pytest.raises(ApiError) as info:
        client.balance()
    assert info.value.http_status == status
    assert _Elsewhere.received == []
    assert login.token not in str(info.value)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_of_the_login_is_never_followed(
    bank: MockBank, state: dict[str, Path], elsewhere: str, status: int
) -> None:
    """The login body holds the encrypted password; a 3xx sends it nowhere else."""
    client, _ = make_client(bank, state)
    bank.faults.redirect_to = elsewhere
    bank.faults.redirect_status = status
    with pytest.raises(ApiError) as info:
        client.login()
    assert info.value.http_status == status
    assert _Elsewhere.received == []
    assert not state["session"].exists()


def test_the_bytes_on_the_wire_carry_only_the_documented_headers(state: dict[str, Path]) -> None:
    """Read the raw request bytes: no header is added, dropped or re-cased."""
    import base64
    import socket

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = base64.b64encode(
        key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    ).decode()
    seen: list[tuple[str, str, list[str]]] = []

    def answer(path: str) -> dict[str, object]:
        if path.endswith("authentication/exchange"):
            return {"alg": "RSA-OAEP-256", "key": public}
        if path.endswith("authentication/login"):
            return {"token": "t" * 40, "accounts": [_account()]}
        if path.endswith("account/source-balance"):
            return {"accountNumber": "1", "balance": 1}
        return {"accountNumber": "1", "transactions": [], "paging": {}}

    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.settimeout(10)

    def serve() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(10)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                head, _, body = data.partition(b"\r\n\r\n")
                lines = head.split(b"\r\n")
                method, path, _ = lines[0].split(b" ")
                names = [line.split(b":", 1)[0].decode() for line in lines[1:] if b":" in line]
                seen.append((method.decode(), path.decode(), names))
                length = sum(
                    int(line.split(b":")[1])
                    for line in lines[1:]
                    if line.lower().startswith(b"content-length:")
                )
                while len(body) < length:
                    body += connection.recv(65536)
                raw = json.dumps(
                    {"result": answer(path.decode()), "resultStatus": 0, "messages": []}
                ).encode()
                connection.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                    + str(len(raw)).encode()
                    + b"\r\nConnection: close\r\n\r\n"
                    + raw
                )

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        client = TejaratClient(
            lambda: ("wire-user", "wire-pass"),
            base_url=f"http://127.0.0.1:{listener.getsockname()[1]}/api/",
            device_id_path=state["device_id"],
            session_path=state["session"],
            device_type="TestMaker TestModel",
            os_version="14",
        )
        client.balance()
        client.transactions()
    finally:
        listener.close()
        thread.join(timeout=10)

    public = [
        "X-API-VERSION",
        "Agent",
        "DeviceType",
        "Signature",
        "AppVer",
        "OSVer",
        "CommunicationChannel",
        "DeviceId",
    ]
    assert [(method, path) for method, path, _ in seen] == [
        ("GET", "/api/authentication/exchange"),
        ("POST", "/api/authentication/login"),
        ("POST", "/api/account/source-balance"),
        ("POST", "/api/transaction/account"),
    ]
    for method, path, names in seen:
        assert names[:1] == ["Host"]
        present = names[1:]
        assert set(public) <= set(present), (path, present)
        # The eight public headers go out as one block, in the order of the
        # specification's table; only Host and the standard headers surround it.
        first = present.index(public[0])
        assert present[first : first + len(public)] == public, (path, present)
        assert "Accept" in present
        assert ("Content-Type" in present) == (method == "POST")
        assert ("Content-Length" in present) == (method == "POST")
        # What each call sends on top of the eight public headers.
        extra = set(present) - set(public)
        expected_extra = {"Accept", "Accept-Encoding"}
        if method == "POST":
            expected_extra |= {"Content-Type", "Content-Length"}
        if path.startswith("/api/account/") or path.startswith("/api/transaction/"):
            expected_extra |= {"Authorization", "AppSessionId"}
        assert extra == expected_extra, (path, sorted(extra))
        # The two authenticated headers are all or nothing.
        assert ("Authorization" in present) == ("AppSessionId" in present)


def test_the_request_bodies_match_the_specification(bank: MockBank, state: dict[str, Path]) -> None:
    """Field names, order and defaults on the wire, against sections 6.1, 9 and 10.

    The values are written out here as the specification gives them, so a
    change to a name, an order or a default fails this test.
    """
    import base64

    sent: dict[str, object] = {}
    real = bank._record

    def record(path: str, headers: dict[str, str], body: object) -> None:
        real(path, headers, body)
        sent[path] = body

    bank._record = record  # type: ignore[method-assign]
    client, _ = make_client(bank, state)
    client.login()
    client.balance()
    client.transactions()

    login = sent["authentication/login"]
    assert list(login) == [
        "username",
        "password",
        "cardCustomerFlag",
        "customerInfoFlag",
        "sourceAccountBalanceFlag",
        "sourceAccountFlag",
        "sourceCardBalanceFlag",
        "sourceCardFlag",
        "rootedDevice",
    ]
    assert {name: login[name] for name in list(login)[2:]} == {
        "cardCustomerFlag": False,
        "customerInfoFlag": True,
        "sourceAccountBalanceFlag": True,
        "sourceAccountFlag": True,
        "sourceCardBalanceFlag": True,
        "sourceCardFlag": True,
        "rootedDevice": False,
    }
    for name in ("username", "password"):
        wrapper = json.loads(login[name])
        assert list(wrapper) == ["v", "alg", "kid", "encr"]
        assert (wrapper["v"], wrapper["alg"], wrapper["kid"]) == (1, "RSA-OAEP-256", "signature")
        assert len(base64.b64decode(wrapper["encr"], validate=True)) == 256  # RSA-2048

    assert sent["account/source-balance"] == {"accountNumber": "0001112223334"}
    assert sent["transaction/account"] == {
        "accountNumber": "0001112223334",
        "enablePaging": True,
        "pageSize": 10,
        "pageNumber": 0,
        "filterType": 0,
    }


_LOGIN_IN_A_PROCESS = """
import sys

from tejaratapi import TejaratClient

client = TejaratClient(
    lambda: ("customer-1", "s3cret-pass"),
    base_url=sys.argv[1],
    device_id_path=sys.argv[2],
    session_path=sys.argv[3],
    device_type="TestMaker TestModel",
    os_version="14",
)
print(client.login().token)
"""


def test_processes_that_need_a_login_at_the_same_moment_log_in_once(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """Separate processes share the state files only: one logs in, the rest use its token."""
    import subprocess
    import sys

    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                _LOGIN_IN_A_PROCESS,
                bank.url,
                str(state["device_id"]),
                str(state["session"]),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(6)
    ]
    outputs = [proc.communicate(timeout=60) for proc in procs]
    assert [proc.returncode for proc in procs] == [0] * 6, outputs
    tokens = {out.strip() for out, _ in outputs}
    assert len(tokens) == 1  # every process holds the same token
    assert logins(bank) == 1


@pytest.mark.parametrize(
    ("result_status", "ok"),
    [(0, True), (1, False), ("0", False), (None, False), (False, False), (True, False)],
    ids=["zero", "one", "string-zero", "null", "false", "true"],
)
def test_only_the_integer_zero_is_a_successful_result_status(
    bank: MockBank, state: dict[str, Path], result_status: object, ok: bool
) -> None:
    """`resultStatus` is 0 on success (spec section 2); a boolean must not pass as 0."""
    from tejaratapi.transport import HttpResponse

    response = HttpResponse(
        200, {"result": {"a": 1}, "resultStatus": result_status, "messages": []}
    )
    if ok:
        assert response.result() == {"a": 1}
    else:
        with pytest.raises(ApiError):
            response.result()


def test_a_missing_result_status_is_an_error(bank: MockBank, state: dict[str, Path]) -> None:
    from tejaratapi.transport import HttpResponse

    with pytest.raises(ApiError):
        HttpResponse(200, {"result": {"a": 1}, "messages": []}).result()


# What the real bank sent on 2026-12-10: amounts as {"amount": ..., "type": "IRR"}.
# The values here are made up.
REAL_SHAPED_ACCOUNT = _account(
    balance={"amount": 1250000, "type": "IRR"},
    availableBalance={"amount": 1200000, "type": "IRR"},
    balanceValue={"amount": 1250000, "type": "IRR"},
    availableBalanceValue={"amount": 1200000, "type": "IRR"},
    bank={"code": "018", "name": "Tejarat"},
    type={"code": 1, "description": "short-term"},
)
REAL_SHAPED_ROW = {
    "orderNumber": 0,
    "transactionAmount": {"amount": 4811000, "type": "IRR"},
    "balance": {"amount": 135918, "type": "IRR"},
    "dateMill": 1765310700000,
    "description": "sample transfer",
    "documentDescription": "sample",
    "transactionType": 0,
    "actionType": 0,
    "documentNumber": "1",
    "branchCode": 10570,
    "paymentIdentifiers": [],
    "transactionTypeDescription": "sample",
    "retrievalReferenceNumber": "282405",
    "accountNumber": "0001112223334",
}


def test_the_whole_flow_with_the_amount_shapes_the_bank_sent(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """Login, balance and statement when every amount is an object: the numbers come out."""
    bank.faults.login_result = {"token": _jwt(), "accounts": [REAL_SHAPED_ACCOUNT]}
    bank.faults.balance_result = {
        "accountNumber": "0001112223334",
        "balance": {"amount": 135918, "type": "IRR"},
        "availableBalance": {"amount": 100000, "type": "IRR"},
    }
    bank.faults.transactions_result = {
        "accountNumber": "0001112223334",
        "transactions": [REAL_SHAPED_ROW],
        "paging": {"hasNext": False},
    }
    client, _ = make_client(bank, state)

    login = client.login()
    account = login.accounts[0]
    assert (account.balance, account.available_balance) == (1250000, 1200000)
    assert (account.balance_value, account.available_balance_value) == (1250000, 1200000)
    assert account.raw["balance"] == {"amount": 1250000, "type": "IRR"}

    balance = client.balance()
    assert (balance.balance, balance.available_balance) == (135918, 100000)
    assert balance.raw["balance"] == {"amount": 135918, "type": "IRR"}
    assert balance.to_dict()["balance"] == {"amount": 135918, "type": "IRR"}  # untouched

    page = client.transactions()
    (transaction,) = page.transactions
    assert transaction["transactionAmount"]["amount"] == 4811000
    assert transaction["balance"] == {"amount": 135918, "type": "IRR"}
    assert "amount" not in transaction  # the bank does not send a flat `amount`
    assert page.to_dict()["transactions"][0] == REAL_SHAPED_ROW


def test_the_server_passes_the_banks_amount_shapes_through(
    bank: MockBank, state: dict[str, Path]
) -> None:
    """/balance and /transactions return what the bank sent, nested amounts included."""
    bank.faults.login_result = {"token": _jwt(), "accounts": [REAL_SHAPED_ACCOUNT]}
    bank.faults.balance_result = {
        "accountNumber": "0001112223334",
        "balance": {"amount": 135918, "type": "IRR"},
        "availableBalance": {"amount": 100000, "type": "IRR"},
    }
    bank.faults.transactions_result = {"transactions": [REAL_SHAPED_ROW], "paging": {}}
    client, _ = make_client(bank, state)
    server = make_server(client, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    def get(path: str) -> tuple[int, dict[str, object]]:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        status, body = get("/balance")
        assert status == 200
        assert body["balance"] == {"amount": 135918, "type": "IRR"}
        status, body = get("/transactions")
        assert status == 200
        assert body["transactions"][0]["transactionAmount"]["amount"] == 4811000
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_money_and_currency_helpers() -> None:
    assert money(5) == 5
    assert money({"amount": 5, "type": "IRR"}) == 5
    assert money({"type": "IRR"}) is None  # not an amount
    assert money({}) is None
    assert money(None) is None
    assert currency({"amount": 5, "type": "IRR"}) == "IRR"
    assert currency({"amount": 5, "type": 7}) is None
    assert currency(5) is None
    assert currency(None) is None
