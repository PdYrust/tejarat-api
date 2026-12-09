"""The Tejarat Bank mobile-bank API client.

Flow (spec section 3)::

    GET  authentication/exchange    -> RSA public key
    POST authentication/login       -> token (JWT, 30 minutes) + accounts
    POST account/source-balance     -> balance
    POST transaction/account        -> statement

Logins are kept to a minimum. The token is reused for its whole lifetime,
across calls and across processes, and a new login happens only when the
token has expired or a call answered HTTP 401.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Any

from .constants import (
    DEFAULT_DEVICE_ID_PATH,
    DEFAULT_FILTER_TYPE,
    DEFAULT_PAGE_NUMBER,
    DEFAULT_PAGE_SIZE,
    DEFAULT_SESSION_PATH,
    DEFAULT_TIMEOUT_SECONDS,
    ENC_ALG,
    ENV_ACCOUNT_NUMBER,
    ENV_DEVICE_ID_PATH,
    ENV_DEVICE_TYPE,
    ENV_OS_VERSION,
    ENV_PASSWORD,
    ENV_SESSION_PATH,
    ENV_USERNAME,
    LOGIN_FLAGS,
    PATH_BALANCE,
    PATH_EXCHANGE,
    PATH_LOGIN,
    PATH_TRANSACTIONS,
)
from .crypto import Encryptor
from .errors import (
    AccountSelectionError,
    ApiError,
    AuthenticationError,
    ConfigurationError,
    ExchangeError,
    StorageError,
)
from .headers import authenticated_headers, public_headers
from .models import Account, Balance, KeyExchange, LoginResult, TransactionPage
from .storage import DeviceIdStore, FileLock, SessionStore
from .transport import HttpClient

__all__ = ["TejaratClient", "select_account"]

Credentials = tuple[str, str]
CredentialProvider = Callable[[], Credentials]
# A token is treated as expired this many seconds early so that it cannot
# die between the check and the moment the bank receives the request.
_EXPIRY_LEEWAY_SECONDS = 30.0
# A session minted for a different identity or API host is never reused.
_SESSION_VERSION = 1


def select_account(accounts: tuple[Account, ...]) -> Account:
    """Choose the account to use: the default one, else the first with a number."""
    usable = [account for account in accounts if account.account_number]
    if not usable:
        raise AccountSelectionError(
            "the login returned no account number; pass account_number explicitly"
        )
    for account in usable:
        if account.is_default:
            return account
    return usable[0]


def _object_or_raise(result: object, what: str) -> Mapping[str, Any]:
    """A ``result`` that must be a JSON object, or a clear error instead of an empty one."""
    if not isinstance(result, Mapping):
        raise ApiError(f"{what} is not a JSON object")
    return result


class TejaratClient:
    """Client for exchange, login, balance and statement.

    Credentials are never stored on the instance. ``credentials`` is called
    only at the moment a login is actually needed. Pass ``username`` as well
    when it is known, so that a session stored for another user is not reused.
    """

    def __init__(
        self,
        credentials: CredentialProvider,
        *,
        username: str | None = None,
        account_number: str | None = None,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        device_id: str | None = None,
        device_id_path: str | os.PathLike[str] | None = None,
        session_path: str | os.PathLike[str] | None = None,
        device_type: str | None = None,
        os_version: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if device_id is not None and device_id_path is not None:
            raise ValueError("pass either device_id or device_id_path, not both")
        self._credentials = credentials
        # Known only when given up front; otherwise learned at the first login.
        self._username = username or None
        self._account_number = account_number or None
        self._http = (
            HttpClient(base_url, timeout=timeout) if base_url else HttpClient(timeout=timeout)
        )
        self._explicit_device_id = device_id
        self._device_store = DeviceIdStore(device_id_path or DEFAULT_DEVICE_ID_PATH)
        self._session_store = SessionStore(session_path or DEFAULT_SESSION_PATH)
        self._device_type = device_type
        self._os_version = os_version
        self._clock = clock
        self._login: LoginResult | None = None
        self._login_loaded = False
        self._login_lock = threading.Lock()

    # -- construction ------------------------------------------------------

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        prompt: Callable[[str], str] | None = None,
        **options: Any,
    ) -> TejaratClient:
        """Build a client whose credentials come from environment variables or a prompt.

        Reads ``TEJARAT_USERNAME`` and ``TEJARAT_PASSWORD``. A missing value
        is asked for with ``prompt`` (a secret prompt by default) only when a
        login is actually needed. ``TEJARAT_ACCOUNT_NUMBER``,
        ``TEJARAT_DEVICE_TYPE``, ``TEJARAT_OS_VERSION``,
        ``TEJARAT_DEVICE_ID_FILE`` and ``TEJARAT_SESSION_FILE`` are used as
        the matching options when given.
        """
        import getpass

        source: Mapping[str, str] = os.environ if env is None else env
        ask_username = prompt or input
        ask_password = prompt or getpass.getpass

        def credentials() -> Credentials:
            username = source.get(ENV_USERNAME)
            password = source.get(ENV_PASSWORD)
            if username is None:
                username = ask_username("Tejarat username: ")
            if password is None:
                password = ask_password("Tejarat password: ")
            if not username or not password:
                raise ConfigurationError("username and password are required")
            return username, password

        settings = {
            ENV_ACCOUNT_NUMBER: "account_number",
            ENV_DEVICE_ID_PATH: "device_id_path",
            ENV_SESSION_PATH: "session_path",
            ENV_DEVICE_TYPE: "device_type",
            ENV_OS_VERSION: "os_version",
        }
        for name, option in settings.items():
            if options.get(option) is None and source.get(name):
                options[option] = source[name]
        if options.get("username") is None:
            options["username"] = source.get(ENV_USERNAME)
        return cls(credentials, **options)

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> TejaratClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    @property
    def base_url(self) -> str:
        return self._http.base_url

    @property
    def device_id(self) -> str:
        """The persisted DeviceId: the explicit one, else the stored one, created on first use."""
        if self._explicit_device_id is not None:
            return self._explicit_device_id
        return self._device_store.get_or_create()

    # -- endpoints ---------------------------------------------------------

    def exchange(self) -> tuple[KeyExchange, Encryptor]:
        """Run ``GET authentication/exchange`` and return the key with a ready encryptor."""
        response = self._http.request("GET", PATH_EXCHANGE, headers=self._public_headers())
        result = response.result()
        key = result.get("key") if isinstance(result, Mapping) else None
        if not isinstance(key, str) or not key:
            raise ExchangeError("exchange response has no key")
        alg = result.get("alg")
        if alg != ENC_ALG:
            # Only RSA-OAEP-256 is specified; a key announced for anything else
            # must not be used as if it were one.
            raise ExchangeError(f"exchange announced an unsupported algorithm: {alg!r}")
        return KeyExchange(alg=alg, key=key), Encryptor.from_base64(key)

    def login(self) -> LoginResult:
        """Return a login, making no request at all while the token is still valid.

        Otherwise it runs exchange + login, stores the result, and returns it.
        """
        with self._login_lock:
            current = self._current_login()
            if current is not None and not self._is_expired(current):
                return current
        return self._login_serialized()

    def balance(self, account_number: str | None = None) -> Balance:
        """Return the balance of ``account_number`` (default: the account of the login)."""
        body = {"accountNumber": self._resolve_account(account_number)}
        result = self._authenticated(PATH_BALANCE, body)
        return Balance.from_dict(_object_or_raise(result, "balance response"))

    def transactions(
        self,
        account_number: str | None = None,
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
        page_number: int = DEFAULT_PAGE_NUMBER,
        filter_type: int = DEFAULT_FILTER_TYPE,
    ) -> TransactionPage:
        """Return one page of the statement of ``account_number``."""
        body = {
            "accountNumber": self._resolve_account(account_number),
            "enablePaging": True,
            "pageSize": page_size,
            "pageNumber": page_number,
            "filterType": filter_type,
        }
        result = self._authenticated(PATH_TRANSACTIONS, body)
        return TransactionPage.from_dict(_object_or_raise(result, "statement response"))

    def logout(self) -> None:
        """Forget the token in memory and in the session file. The DeviceId is kept.

        No request is made: the specification documents no logout endpoint.
        """
        with self._login_lock:
            self._login = None
            self._login_loaded = True
            self._session_store.clear()

    # -- session handling --------------------------------------------------

    def _public_headers(self) -> dict[str, str]:
        return public_headers(
            self.device_id, device_type=self._device_type, os_version=self._os_version
        )

    def _is_expired(self, login: LoginResult) -> bool:
        return login.is_expired(self._clock() + _EXPIRY_LEEWAY_SECONDS)

    def _current_login(self) -> LoginResult | None:
        """The in-memory login, else the one stored on disk by this or another process."""
        if not self._login_loaded:
            self._login = self._read_session()
            self._login_loaded = True
        return self._login

    def _read_session(self) -> LoginResult | None:
        """Load the session file, ignoring one that is unusable or belongs to someone else."""
        data = self._session_store.load()
        if data is None:
            return None
        return self._login_from_session(data)

    def _login_from_session(self, data: Mapping[str, object]) -> LoginResult | None:
        token, username = data.get("token"), data.get("username")
        obtained_at, expires_at = data.get("obtained_at"), data.get("expires_at")
        times_valid = all(
            isinstance(value, int | float) and not isinstance(value, bool)
            for value in (obtained_at, expires_at)
        )
        if not isinstance(token, str) or not token or not isinstance(username, str):
            return None
        if not times_valid or expires_at <= obtained_at:  # type: ignore[operator]
            return None
        # A session minted for another user, DeviceId or API host is never reused.
        owner = self._expected_username()
        if owner is not None and username != owner:
            return None
        if data.get("base_url") != self.base_url or data.get("device_id") != self.device_id:
            return None
        raw_accounts = data.get("accounts")
        return LoginResult(
            token=token,
            username=username,
            obtained_at=float(obtained_at),  # type: ignore[arg-type]
            expires_at=float(expires_at),  # type: ignore[arg-type]
            accounts=tuple(
                Account.from_dict(item)
                for item in (raw_accounts if isinstance(raw_accounts, list) else [])
                if isinstance(item, Mapping)
            ),
        )

    def _expected_username(self) -> str | None:
        """The user this client logs in as, when it is known without asking."""
        if self._username is not None:
            return self._username
        login = self._login
        return login.username if login is not None else None

    def _login_serialized(self) -> LoginResult:
        """Log in under the cross-process lock, unless another process just did."""
        with FileLock(self._session_store.path):
            stored = self._read_session()
            if stored is not None and not self._is_expired(stored):
                self._login = stored
                return stored
            return self._login_now()

    def _login_now(self) -> LoginResult:
        """Run exchange + login with the freshly exchanged key and store the result.

        Always runs under the cross-process file lock and never while
        holding ``_login_lock``. The exchange and the login are two slow
        requests; a thread that waited for the thread lock through them
        would block every other thread, and the two locks taken in opposite
        orders would deadlock.
        """
        username, password = self._credentials()
        _, encryptor = self.exchange()
        body = {
            "username": encryptor.enc_data(username),
            "password": encryptor.enc_data(password),
            **LOGIN_FLAGS,
        }
        response = self._http.request("POST", PATH_LOGIN, headers=self._public_headers(), body=body)
        login = LoginResult.from_response(response.result(), username=username, now=self._clock())
        self._store(login)
        return login

    def _store(self, login: LoginResult) -> None:
        self._login = login
        self._login_loaded = True
        session = {
            "version": _SESSION_VERSION,
            "base_url": self.base_url,
            "device_id": self.device_id,
            "username": login.username,
            "token": login.token,
            "obtained_at": login.obtained_at,
            "expires_at": login.expires_at,
            "accounts": [account.to_dict() for account in login.accounts],
        }
        try:
            self._session_store.save(session)
        except StorageError:
            # The token works without the file; only the next process logs in again.
            pass

    def _resolve_account(self, account_number: str | None) -> str:
        """The account number to use: the argument, else the client default, else the login's."""
        if account_number:
            return account_number
        if self._account_number:
            return self._account_number
        login = self._current_login()
        if login is None or self._is_expired(login):
            # Without a usable session the accounts are unknown; log in to learn them.
            login = self.login()
        return select_account(login.accounts).account_number or ""

    def _authenticated(self, path: str, body: dict[str, object]) -> object:
        """Call an authenticated endpoint; on HTTP 401 log in again and retry once."""
        login = self.login()
        try:
            return self._call(path, body, login)
        except AuthenticationError:
            pass
        return self._call(path, body, self._relogin(login))

    def _relogin(self, rejected: LoginResult) -> LoginResult:
        """Log in again after a 401, unless someone already replaced the rejected token."""
        with FileLock(self._session_store.path):
            current = self._current_login()
            if self._is_replacement(current, rejected):
                return current  # type: ignore[return-value]
            stored = self._read_session()
            if self._is_replacement(stored, rejected):
                self._login = stored
                return stored  # type: ignore[return-value]
            return self._login_now()

    def _is_replacement(self, candidate: LoginResult | None, rejected: LoginResult) -> bool:
        """True when ``candidate`` is a usable login other than the one the bank rejected."""
        return (
            candidate is not None
            and candidate.token != rejected.token
            and not self._is_expired(candidate)
        )

    def _call(self, path: str, body: dict[str, object], login: LoginResult) -> object:
        headers = authenticated_headers(self._public_headers(), login.token)
        return self._http.request("POST", path, headers=headers, body=body).result()
