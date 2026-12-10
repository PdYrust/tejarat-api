"""Errors raised by tejaratapi."""

from __future__ import annotations

from collections.abc import Mapping

__all__ = [
    "AccountSelectionError",
    "ApiError",
    "AuthenticationError",
    "ConfigurationError",
    "CredentialsError",
    "DecryptionError",
    "EncryptionError",
    "ExchangeError",
    "StorageError",
    "TejaratError",
    "TransportError",
]


class TejaratError(Exception):
    """Base class for every error raised by tejaratapi."""


class ConfigurationError(TejaratError):
    """Credentials or settings are missing or unusable."""


class TransportError(TejaratError):
    """No HTTP response was received: DNS, TLS, timeout or a dropped connection."""

    def __init__(self, message: str, *, reason: BaseException | None = None) -> None:
        super().__init__(message)
        self.reason = reason

    @property
    def is_timeout(self) -> bool:
        return isinstance(self.reason, TimeoutError)


class ApiError(TejaratError):
    """The server answered with a non-2xx status or ``resultStatus != 0``."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int | None = None,
        messages: tuple[Mapping[str, object], ...] = (),
        operation: str | None = None,
    ) -> None:
        super().__init__(f"{operation}: {message}" if operation else message)
        self.http_status = http_status
        self.messages = tuple(messages)
        self.operation = operation

    @property
    def code(self) -> object | None:
        """``code`` of the first message in the envelope, if any."""
        return self.messages[0].get("code") if self.messages else None

    @property
    def message_key(self) -> object | None:
        """``messageKey`` of the first message in the envelope, if any."""
        return self.messages[0].get("messageKey") if self.messages else None


class AuthenticationError(ApiError):
    """HTTP 401: the token or the credentials were rejected."""


class DecryptionError(ApiError):
    """The bank answered ``messageKey`` DECRYPTION_FAILED (spec section 11.1).

    Not retried: with the same inputs it fails again, whether the cause is
    the encryption, the headers, the DeviceId, the key or a wrong password.
    """


class CredentialsError(ApiError):
    """The bank rejected the username or the password.

    messageKey AVACAS_WRONG_USERNAME_OR_PASSWORD, seen live on 2026-12-09
    with HTTP 406 and code 109995, the same status and code the
    specification documents for a decryption failure.
    """


class ExchangeError(TejaratError):
    """The key-exchange response is unusable."""


class EncryptionError(TejaratError):
    """A login field could not be encrypted locally."""


class StorageError(TejaratError):
    """The DeviceId or the session file could not be read or written."""

    def __init__(self, message: str, *, path: str, reason: BaseException | None = None) -> None:
        super().__init__(f"{message}: {path}" + (f" ({reason})" if reason is not None else ""))
        self.path = path
        self.reason = reason


class AccountSelectionError(TejaratError):
    """No account number could be determined for a balance or statement call."""
