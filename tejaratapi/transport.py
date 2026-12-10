"""HTTP transport: JSON over HTTPS, exact header names, no redirects.

Built on ``http.client`` because ``urllib`` rewrites header names to title
case and the bank's headers are sent with the spelling of the app.
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from .constants import (
    BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
    RESULT_STATUS_SUCCESS,
)
from .errors import (
    ApiError,
    AuthenticationError,
    CredentialsError,
    DecryptionError,
    TransportError,
)

__all__ = ["HttpClient", "HttpResponse", "api_error_from"]

# Error bodies are short JSON envelopes; cap what is kept so a hostile or
# broken server cannot make the client buffer an arbitrary amount.
_MAX_ERROR_BODY_BYTES = 64 * 1024
# Names of the four endpoints, used to prefix error messages.
_OPERATIONS = {
    "authentication/exchange": "exchange",
    "authentication/login": "login",
    "account/source-balance": "balance",
    "transaction/account": "statement",
}


@dataclass(frozen=True)
class HttpResponse:
    """A received HTTP response: its status and the body decoded as JSON (or None)."""

    status: int
    data: Any = None
    data_text: str = ""
    operation: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def result(self) -> Any:
        """Return ``result`` after checking the status and the envelope's ``resultStatus``."""
        if not self.ok:
            raise api_error_from(self)
        data = self.data
        if not isinstance(data, Mapping):
            raise ApiError(
                f"response body is not a JSON object: {_excerpt(self.data_text)}",
                http_status=self.status,
                operation=self.operation,
            )
        result_status = data.get("resultStatus")
        # Only the integer 0 is success. True == 0 is False, but False == 0 is
        # True in Python, so a boolean must not pass as the status.
        if isinstance(result_status, bool) or result_status != RESULT_STATUS_SUCCESS:
            raise api_error_from(self)
        if "result" not in data:
            raise ApiError(
                "response has no result field", http_status=self.status, operation=self.operation
            )
        return data["result"]


def _excerpt(text: str) -> str:
    return " ".join(text.split())[:200]


def _messages(data: Any) -> tuple[Mapping[str, object], ...]:
    if isinstance(data, Mapping) and isinstance(data.get("messages"), list):
        return tuple(item for item in data["messages"] if isinstance(item, Mapping))
    return ()


def _phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "HTTP error"


def _describe(status: int, messages: tuple[Mapping[str, object], ...], fallback: str) -> str:
    detail = "; ".join(
        f"[{m['messageKey']}]" if m.get("messageKey") else f"[{m.get('code')}]"
        for m in messages
        if m.get("code") or m.get("messageKey")
    )
    text = f"HTTP {status} {_phrase(status)}"
    if detail:
        text += f": {detail}"
    if fallback and not messages:
        text += f": {fallback}"
    return text


# What the bank has been seen to answer, by messageKey.
_DECRYPTION_FAILED = "DECRYPTION_FAILED"  # spec section 11.1
_WRONG_CREDENTIALS = "AVACAS_WRONG_USERNAME_OR_PASSWORD"  # live, 2026-12-09


def api_error_from(response: HttpResponse) -> ApiError:
    """Map a failed response to the most specific error class.

    The messageKey decides. The HTTP status and the message code do not:
    the bank answers HTTP 406 / 109995 for a decryption failure, for a
    wrong password and for a duplicated request alike.
    """
    messages = _messages(response.data)
    fallback = "" if messages else " ".join(response.data_text.split())[:200]
    message = _describe(response.status, messages, fallback)
    common = {
        "http_status": response.status,
        "messages": messages,
        "operation": response.operation,
    }
    keys = {m.get("messageKey") for m in messages}
    if response.status == HTTPStatus.UNAUTHORIZED:
        return AuthenticationError(message, **common)
    if _DECRYPTION_FAILED in keys:
        return DecryptionError(message, **common)
    if _WRONG_CREDENTIALS in keys:
        return CredentialsError(message, **common)
    return ApiError(message, **common)


class HttpClient:
    """Small JSON client bound to one API base URL. A new connection is used per request."""

    def __init__(
        self, base_url: str = BASE_URL, *, timeout: float = DEFAULT_TIMEOUT_SECONDS
    ) -> None:
        parts = urllib.parse.urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("base_url must be an http(s) URL with a host")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self._base = urllib.parse.urlsplit(self.base_url)
        # Verified with the platform trust store. The app has no OkHttp pinning
        # (spec section 0); a custom CA can be supplied through SSL_CERT_FILE.
        self._context = ssl.create_default_context()

    def url(self, path: str) -> str:
        return self.base_url + path.lstrip("/")

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: Mapping[str, str],
        body: Mapping[str, Any] | None = None,
    ) -> HttpResponse:
        """Send one request and return the response whatever its status.

        Raises :class:`TransportError` when no response was received.
        """
        target = self._base.path + path.lstrip("/")
        data = None
        request_headers = {"Accept": "application/json", **headers}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        connection = self._connect()
        try:
            try:
                connection.request(method, target, body=data, headers=request_headers)
                response = connection.getresponse()
                status = response.status
                raw = (
                    response.read() if 200 <= status < 300 else response.read(_MAX_ERROR_BODY_BYTES)
                )
            except (OSError, http.client.HTTPException) as exc:
                raise TransportError(f"{method} {path}: {exc}", reason=exc) from exc
        finally:
            connection.close()
        operation = _OPERATIONS.get(path.strip("/"), path.strip("/"))
        if 300 <= status < 400:
            # http.client does not follow redirects by itself; report one as an
            # error rather than replaying the encrypted body or token elsewhere.
            return HttpResponse(status, None, "", operation)
        return HttpResponse(status, *_decode_body(raw), operation)

    def _connect(self) -> http.client.HTTPConnection:
        base = self._base
        try:
            if base.scheme == "https":
                return http.client.HTTPSConnection(
                    base.hostname, base.port, timeout=self.timeout, context=self._context
                )
            return http.client.HTTPConnection(base.hostname, base.port, timeout=self.timeout)
        except (OSError, http.client.HTTPException) as exc:
            raise TransportError(f"cannot connect to {base.hostname}: {exc}", reason=exc) from exc


def _decode_body(raw: bytes) -> tuple[Any, str]:
    if not raw:
        return None, ""
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text), text
    except ValueError:
        return None, text
