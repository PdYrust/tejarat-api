"""A mock of the four Tejarat endpoints, built from the specification, for tests.

It behaves as the specification says the bank does: it hands out a real RSA
public key, decrypts the two EncData login fields with RSA-OAEP-256 /
MGF1-SHA-256, and serves balance and statement only to the headers of
section 8. Tests steer it through :class:`Faults`.
"""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

PUBLIC_HEADERS = (
    "X-API-VERSION",
    "Agent",
    "DeviceType",
    "Signature",
    "AppVer",
    "OSVer",
    "CommunicationChannel",
    "DeviceId",
)


@dataclass
class Faults:
    """Switches a test sets to make the mock misbehave like a failing bank."""

    exchange_status: int | None = None
    login_status: int | None = None
    login_result_status: int | None = None
    login_result: Any = None
    decrypt_fails: bool = False
    # After a successful decryption, answer the login with HTTP 406 / 109995 and
    # this messageKey, as the bank does for a wrong password.
    login_message_key: str | None = None
    # Answer balance and statement with HTTP 406 and this messageKey.
    authenticated_message_key: str | None = None
    rotate_key_each_exchange: bool = False
    token_lifetime: int = 1800
    token_without_expiry: bool = False
    # status -> number of upcoming balance/statement calls that answer it
    fail_authenticated: dict[int, int] = field(default_factory=dict)
    authenticated_result_status: int | None = None
    balance_result: Any = None
    transactions_result: Any = None
    omit_result: bool = False
    non_json_body: bool = False
    redirect_to: str | None = None
    # A 3xx status answered for balance and statement, with a Location to `redirect_to`.
    redirect_status: int = 302


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class MockBank:
    """The mock server. Use as a context manager; ``url`` is the API base URL."""

    def __init__(self, *, accounts: list[dict[str, Any]] | None = None, port: int = 0) -> None:
        self.faults = Faults()
        self.requests: list[dict[str, Any]] = []
        self.valid_tokens: dict[str, float] = {}
        self.login_count = 0
        self.exchange_count = 0
        self.accounts = accounts
        self._lock = threading.Lock()
        self._new_key()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        self._server.bank = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/"

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def serve_forever(self) -> None:
        """Serve in the calling thread until :meth:`close` runs in another one."""
        self._server.serve_forever()

    def __enter__(self) -> MockBank:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # -- endpoints ---------------------------------------------------------

    def exchange(self, headers: dict[str, str]) -> tuple[int, dict[str, Any]]:
        self.exchange_count += 1
        if self.faults.exchange_status is not None:
            return self.faults.exchange_status, _failure("109999", "EXCHANGE_UNAVAILABLE")
        if self.faults.rotate_key_each_exchange:
            self._new_key()
        return 200, _success({"alg": "RSA-OAEP-256", "key": self.public_key_b64})

    def login(self, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self.login_count += 1
        if self.faults.login_status is not None:
            return self.faults.login_status, _failure("109998", "LOGIN_UNAVAILABLE")
        if self.faults.decrypt_fails or not self._decrypt_login(body):
            # Spec section 11.1.
            return 406, _failure("109995", "DECRYPTION_FAILED")
        if self.faults.login_message_key is not None:
            # Same status and code as a decryption failure; only the messageKey differs.
            return 406, _failure("109995", self.faults.login_message_key)
        if self.faults.login_result_status is not None:
            return 200, _failure("109997", "LOGIN_REJECTED")
        if self.faults.login_result is not None:
            result = self.faults.login_result
            if isinstance(result, dict) and isinstance(result.get("token"), str):
                self._register(result["token"])
            return 200, _success(result)
        return 200, _success(
            {
                "token": self._mint_token(),
                "customerInfo": {"name": "Test Customer"},
                "accounts": self.accounts if self.accounts is not None else [_account()],
                "cards": [],
                "updateAvailability": False,
                "currentVersion": "5.0.17.1",
                "currentVersionUrl": "",
                "firstLogin": False,
                "accountSetupRequired": False,
            }
        )

    def balance(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.faults.balance_result is not None:
            return _success(self.faults.balance_result)
        return _success(
            {
                "accountNumber": body.get("accountNumber", ""),
                "balance": 1250000,
                "availableBalance": 1200000,
                "balanceValue": 1250000,
                "availableBalanceValue": 1200000,
                "lastBalanceUpdateDateMill": 1765310400000,
            }
        )

    def transactions(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.faults.transactions_result is not None:
            return _success(self.faults.transactions_result)
        return _success(
            {
                "accountNumber": body.get("accountNumber", ""),
                "transactions": [
                    {
                        "amount": 500000,
                        "balance": 1250000,
                        "dateMill": 1765310400000,
                        "description": "deposit",
                        "transactionType": 1,
                        "actionType": 2,
                        "documentNumber": "DOC-1",
                        "branchCode": "0123",
                        "paymentIdentifier": "PID-1",
                        "transactionTypeDescription": "transfer",
                        "retrievalReferenceNumber": "RRN-1",
                    }
                ],
                "paging": {"pageNumber": body.get("pageNumber", 0), "hasNext": False},
            }
        )

    # -- helpers -----------------------------------------------------------

    def _new_key(self) -> None:
        self._private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        der = self._private_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.public_key_b64 = base64.b64encode(der).decode("ascii")

    def _decrypt_login(self, body: dict[str, Any]) -> bool:
        try:
            username = json.loads(body["username"])
            password = json.loads(body["password"])
            self.last_username = self._decrypt(username["encr"]).decode("utf-8")
            self.last_password = self._decrypt(password["encr"]).decode("utf-8")
        except Exception:
            return False
        return True

    def _decrypt(self, ciphertext_b64: str) -> bytes:
        ciphertext = base64.b64decode(ciphertext_b64, validate=True)
        if len(ciphertext) != self._private_key.key_size // 8:
            raise ValueError("ciphertext length does not match the key size")
        return self._private_key.decrypt(
            base64.b64decode(ciphertext_b64),
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )

    def _mint_token(self) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {"sub": "customer", "iat": now}
        if not self.faults.token_without_expiry:
            claims["exp"] = now + self.faults.token_lifetime
        header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        payload = _b64url(json.dumps(claims).encode())
        token = f"{header}.{payload}.{_b64url(secrets.token_bytes(32))}"
        self._register(token, now)
        return token

    def _register(self, token: str, now: float | None = None) -> None:
        with self._lock:
            self.valid_tokens[token] = (time.time() if now is None else now) + (
                self.faults.token_lifetime
            )

    def is_valid(self, token: str) -> bool:
        with self._lock:
            expiry = self.valid_tokens.get(token)
        return expiry is not None and time.time() < expiry

    def _authorized(self, headers: dict[str, str]) -> bool:
        authorization = headers.get("Authorization", "")
        return (
            authorization.startswith("Basic ")
            and self.is_valid(authorization[len("Basic ") :])
            and headers.get("AppSessionId") == "UNTRUSTED_DEVICE"
        )

    def _record(self, path: str, headers: dict[str, str], body: Any) -> None:
        with self._lock:
            self.requests.append({"path": path, "headers": dict(headers), "body": body})

    def requests_for(self, path: str) -> list[dict[str, Any]]:
        with self._lock:
            return [request for request in self.requests if request["path"] == path]

    def take_authenticated_failure(self) -> int | None:
        """Consume one planned failure of an authenticated call, if any."""
        with self._lock:
            for status, remaining in list(self.faults.fail_authenticated.items()):
                if remaining <= 0:
                    continue
                if remaining == 1:
                    del self.faults.fail_authenticated[status]
                else:
                    self.faults.fail_authenticated[status] = remaining - 1
                return status
        return None


def _success(result: Any) -> dict[str, Any]:
    return {"result": result, "resultStatus": 0, "messages": []}


def _failure(code: str, key: str) -> dict[str, Any]:
    return {"resultStatus": 1, "messages": [{"code": code, "messageKey": key}]}


def _account(**overrides: Any) -> dict[str, Any]:
    account = {
        "accountNumber": "0001112223334",
        "iban": "IR000120000000001112223334",
        "isActive": True,
        "availableBalance": 1200000,
        "balance": 1250000,
        "bank": "TEJARAT",
        "branch": "0123",
        "isDefault": True,
        "isMask": False,
        "orderNumber": 1,
        "title": "main",
        "type": 1,
        "lastBalanceUpdateDateMill": 1765310400000,
        "availableBalanceValue": 1200000,
        "balanceValue": 1250000,
    }
    account.update(overrides)
    return account


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ThreadingHTTPServer

    def log_message(self, format: str, *args: object) -> None:
        return None

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def _handle(self, method: str) -> None:
        bank: MockBank = self.server.bank  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        headers = {key: value for key, value in self.headers.items()}
        path = self.path.removeprefix("/api/")
        bank._record(path, headers, body)
        status, payload = self._route(bank, method, path, headers, body)
        self._reply(status, payload)

    def _route(
        self,
        bank: MockBank,
        method: str,
        path: str,
        headers: dict[str, str],
        body: Any,
    ) -> tuple[int, dict[str, Any]]:
        faults = bank.faults
        if faults.redirect_to is not None:
            return faults.redirect_status, {"location": faults.redirect_to}
        if method == "GET" and path == "authentication/exchange":
            return bank.exchange(headers)
        if not isinstance(body, dict):
            return 400, _failure("109996", "BAD_REQUEST")
        if method == "POST" and path == "authentication/login":
            return bank.login(headers, body)
        if method == "POST" and path in ("account/source-balance", "transaction/account"):
            planned = bank.take_authenticated_failure()
            if planned is not None:
                # Spec section 11.2: an empty body.
                return planned, {}
            if faults.authenticated_result_status is not None:
                return 200, _failure("109994", "CALL_REJECTED")
            if faults.authenticated_message_key is not None:
                return 406, _failure("109995", faults.authenticated_message_key)
            authorization = headers.get("Authorization", "")
            token = authorization[len("Basic ") :] if authorization.startswith("Basic ") else ""
            if not bank._authorized(headers):
                if bank.is_valid(token):
                    return 400, _failure("109996", "BAD_REQUEST")
                return 401, {}
            result = (
                bank.balance(body) if path == "account/source-balance" else bank.transactions(body)
            )
            if faults.omit_result:
                return 200, {"resultStatus": 0, "messages": []}
            return 200, result
        return 404, _failure("109993", "NOT_FOUND")

    def _reply(self, status: int, payload: dict[str, Any]) -> None:
        bank: MockBank = self.server.bank  # type: ignore[attr-defined]
        if 300 <= status < 400:
            self.send_response(status)
            self.send_header("Location", payload["location"])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if bank.faults.non_json_body:
            raw = b"<html>maintenance</html>"
        else:
            raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
