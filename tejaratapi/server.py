"""A local HTTP server exposing the account as JSON: ``GET /balance`` and ``GET /transactions``.

One client serves every request, so the token is reused for its full
30-minute lifetime no matter how many requests arrive. Start it with::

    tejaratapi-server                 # 127.0.0.1:8765
    tejaratapi-server --port 9000

Endpoints:

- ``GET /balance``: the result of ``account/source-balance``
- ``GET /transactions?page_size=10&page=0&filter_type=0``: one page of ``transaction/account``
- ``GET /healthz``: liveness, makes no call to the bank
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import sys
import threading
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .client import TejaratClient
from .constants import (
    BASE_URL,
    DEFAULT_FILTER_TYPE,
    DEFAULT_PAGE_NUMBER,
    DEFAULT_PAGE_SIZE,
    ENV_SERVER_TOKEN,
)
from .errors import (
    AccountSelectionError,
    ApiError,
    AuthenticationError,
    ConfigurationError,
    DecryptionError,
    ExchangeError,
    StorageError,
    TejaratError,
    TransportError,
)

__all__ = ["main", "serve"]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
_MAX_QUERY_BYTES = 2048


class ServerToken:
    """The bearer token a caller must present when the server is not on loopback."""

    def __init__(self, value: str | None) -> None:
        self.value = value or None

    @classmethod
    def from_env(cls, env: dict[str, str]) -> ServerToken:
        return cls(env.get(ENV_SERVER_TOKEN))

    def matches(self, header: str | None) -> bool:
        if self.value is None:
            return False
        return hmac.compare_digest(header or "", f"Bearer {self.value}")


def make_server(
    client: TejaratClient,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    token: str | None = None,
) -> ThreadingHTTPServer:
    """Build the HTTP server for ``client`` without starting it."""
    if not _is_loopback(host) and not token:
        raise ConfigurationError(
            f"serving on {host} needs {ENV_SERVER_TOKEN} or --token, "
            "otherwise anyone who can reach the port can read the account"
        )
    handler = _make_handler(client, ServerToken(token), threading.Lock())
    return ThreadingHTTPServer((host, port), handler)


def serve(
    client: TejaratClient,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    token: str | None = None,
) -> None:
    """Serve ``client`` until interrupted."""
    server = make_server(client, host, port, token=token)
    print(f"tejaratapi {__version__} serving on http://{host}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _make_handler(
    client: TejaratClient, token: ServerToken, bank_lock: threading.Lock
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = f"tejaratapi/{__version__}"

        def do_GET(self) -> None:
            self._handle()

        def do_HEAD(self) -> None:
            self._handle(head=True)

        def log_message(self, format: str, *args: object) -> None:
            sys.stderr.write(f"{self.address_string()} - {format % args}\n")

        def _handle(self, *, head: bool = False) -> None:
            url = urlsplit(self.path)
            authenticate = False
            try:
                if not self._allowed():
                    authenticate = True
                    status, payload = (
                        401,
                        {
                            "error": {
                                "type": "unauthorized",
                                "message": "a valid bearer token is required",
                            }
                        },
                    )
                else:
                    status, payload = self._route(url.path, url.query)
            except TejaratError as exc:
                status, payload = _error_response(exc)
            except Exception as exc:  # noqa: BLE001 - one bad request must not kill the thread
                status, payload = 500, {"error": {"type": "internal", "message": str(exc)}}
            try:
                self._reply(status, payload, head=head, authenticate=authenticate)
            except OSError:
                # The caller went away before the answer was written.
                pass

        def _allowed(self) -> bool:
            """A server started without a token is open; otherwise the bearer token is required."""
            if token.value is None:
                return True
            return token.matches(self.headers.get("Authorization"))

        def _route(self, path: str, query: str) -> tuple[int, Any]:
            if path == "/healthz":
                return 200, {"status": "ok"}
            if len(query) > _MAX_QUERY_BYTES:
                return 400, {"error": {"type": "bad_request", "message": "query string too long"}}
            if path == "/balance":
                self._reject_unknown(query, ())
                with bank_lock:  # one call to the bank at a time: it refuses identical
                    return 200, client.balance().to_dict()  # requests sent together
            if path == "/transactions":
                options = self._transaction_options(query)
                with bank_lock:
                    return 200, client.transactions(**options).to_dict()
            return 404, {"error": {"type": "not_found", "message": f"no such path: {path}"}}

        def _transaction_options(self, query: str) -> dict[str, int]:
            self._reject_unknown(query, ("page_size", "page", "filter_type"))
            values = parse_qs(query, keep_blank_values=True)
            return {
                "page_size": self._integer(values, "page_size", DEFAULT_PAGE_SIZE, minimum=1),
                "page_number": self._integer(values, "page", DEFAULT_PAGE_NUMBER, minimum=0),
                "filter_type": self._integer(values, "filter_type", DEFAULT_FILTER_TYPE),
            }

        def _reject_unknown(self, query: str, allowed: tuple[str, ...]) -> None:
            for name in parse_qs(query, keep_blank_values=True):
                if name not in allowed:
                    raise _BadRequest(f"unknown query parameter: {name}")

        @staticmethod
        def _integer(
            values: dict[str, list[str]], name: str, default: int, *, minimum: int | None = None
        ) -> int:
            raw = values.get(name, [str(default)])
            if len(raw) != 1:
                raise _BadRequest(f"{name} must be given once")
            try:
                value = int(raw[0])
            except ValueError:
                raise _BadRequest(f"{name} must be an integer") from None
            if minimum is not None and value < minimum:
                raise _BadRequest(f"{name} must be at least {minimum}")
            return value

        def _reply(
            self, status: int, payload: Any, *, head: bool, authenticate: bool = False
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if authenticate:
                self.send_header("WWW-Authenticate", 'Bearer realm="tejaratapi"')
            self.end_headers()
            if not head:
                self.wfile.write(body)

    return Handler


class _BadRequest(TejaratError):
    """A malformed request to the local server."""


def _error_response(exc: TejaratError) -> tuple[int, dict[str, Any]]:
    status, kind = 500, "error"
    for cls in type(exc).__mro__:
        if cls in _STATUS_BY_ERROR:
            status, kind = _STATUS_BY_ERROR[cls]
            break
    return status, {"error": {"type": kind, "message": str(exc)}}


_STATUS_BY_ERROR: dict[type[TejaratError], tuple[int, str]] = {
    _BadRequest: (400, "bad_request"),
    ConfigurationError: (500, "configuration"),
    AccountSelectionError: (500, "configuration"),
    StorageError: (500, "storage"),
    TransportError: (504, "transport"),
    ExchangeError: (502, "exchange"),
    DecryptionError: (502, "decryption"),
    AuthenticationError: (502, "authentication"),
    ApiError: (502, "api"),
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tejaratapi-server",
        description="Serve the balance and statement of a Tejarat Bank account as JSON.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help=f"API base URL, for a mock or a proxy (default: {BASE_URL})",
    )
    parser.add_argument(
        "--host", default=DEFAULT_HOST, help=f"address to listen on (default: {DEFAULT_HOST})"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"port to listen on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--token",
        metavar="TOKEN",
        help=(
            "bearer token callers must send as 'Authorization: Bearer <token>'; "
            f"required when --host is not loopback ({ENV_SERVER_TOKEN})"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    token = args.token or _server_token_from_env()
    try:
        client = TejaratClient.from_env(base_url=args.base_url)
        serve(client, args.host, args.port, token=token)
    except TejaratError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("cancelled", file=sys.stderr)
        return 130
    return 0


def _server_token_from_env() -> str | None:
    import os

    return os.environ.get(ENV_SERVER_TOKEN) or None


if __name__ == "__main__":
    sys.exit(main())
