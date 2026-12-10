"""Response models.

Every model keeps the untouched JSON in ``raw`` so that fields the
specification does not name stay reachable. Values are passed through exactly
as the bank sent them; nothing is converted.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .constants import TOKEN_LIFETIME_SECONDS
from .errors import ApiError

__all__ = [
    "Account",
    "Balance",
    "KeyExchange",
    "LoginResult",
    "TransactionPage",
    "jwt_lifetime",
    "money",
    "currency",
    "transaction_amount",
    "transaction_text",
]


def money(value: object) -> object:
    """The numeric part of an amount as the bank sends it.

    An amount is either a plain number or, as the bank answered on
    2026-12-10, ``{"amount": 135918, "type": "IRR"}``. Anything else is
    returned unchanged, and None stays None.
    """
    if isinstance(value, Mapping) and "amount" in value:
        return value.get("amount")
    if isinstance(value, Mapping):
        # A Mapping without an amount is not an amount at all.
        return None
    return value


def transaction_amount(transaction: Mapping[str, Any]) -> object:
    """The amount of a transaction.

    The bank sends it as ``transactionAmount``; the specification calls it
    ``amount``. Either may be a number or an ``{"amount": ..., "type": ...}``
    object; the number is returned.
    """
    return money(transaction.get("transactionAmount", transaction.get("amount")))


def transaction_text(transaction: Mapping[str, Any]) -> str:
    """Everything in a transaction that a reference could appear in.

    The texts, the document number and the retrieval reference number, and
    the payment identifiers, joined with spaces.
    """
    parts = [
        str(transaction.get(name, ""))
        for name in (
            "description",
            "documentDescription",
            "transactionTypeDescription",
            "documentNumber",
            "retrievalReferenceNumber",
        )
    ]
    for identifier in transaction.get("paymentIdentifiers") or []:
        parts.append(identifier if isinstance(identifier, str) else json.dumps(identifier))
    return " ".join(parts)


def currency(value: object) -> str | None:
    """The currency of an amount such as ``{"amount": 1, "type": "IRR"}``, else None."""
    if isinstance(value, Mapping) and isinstance(value.get("type"), str):
        return value["type"]
    return None


def jwt_lifetime(token: str) -> float | None:
    """Return ``exp - iat`` from a JWT payload without verifying it, or None if unreadable."""
    parts = token.split(".")
    if len(parts) < 3:
        return None
    payload = parts[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(claims, Mapping):
        return None
    exp, iat = claims.get("exp"), claims.get("iat")
    if isinstance(exp, int | float) and isinstance(iat, int | float) and exp > iat:
        return float(exp - iat)
    return None


def _objects(value: object) -> tuple[Mapping[str, Any], ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, Mapping))


@dataclass(frozen=True)
class KeyExchange:
    """Result of ``authentication/exchange`` (spec section 4)."""

    alg: str
    key: str = field(repr=False)


@dataclass(frozen=True)
class Account:
    """One entry of ``accounts`` in the login result (spec section 6.3)."""

    raw: Mapping[str, Any] = field(repr=False)
    account_number: str | None = None
    iban: str | None = None
    is_active: bool | None = None
    available_balance: Any = None
    balance: Any = None
    bank: Any = None
    branch: Any = None
    is_default: bool | None = None
    is_mask: bool | None = None
    order_number: Any = None
    title: str | None = None
    type: Any = None
    last_balance_update_date_mill: int | None = None
    available_balance_value: Any = None
    balance_value: Any = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Account:
        return cls(
            raw=raw,
            account_number=raw.get("accountNumber"),
            iban=raw.get("iban"),
            is_active=raw.get("isActive"),
            available_balance=money(raw.get("availableBalance")),
            balance=money(raw.get("balance")),
            bank=raw.get("bank"),
            branch=raw.get("branch"),
            is_default=raw.get("isDefault"),
            is_mask=raw.get("isMask"),
            order_number=raw.get("orderNumber"),
            title=raw.get("title"),
            type=raw.get("type"),
            last_balance_update_date_mill=raw.get("lastBalanceUpdateDateMill"),
            available_balance_value=money(raw.get("availableBalanceValue")),
            balance_value=money(raw.get("balanceValue")),
        )

    def to_dict(self) -> dict[str, Any]:
        return dict(self.raw)


@dataclass(frozen=True)
class LoginResult:
    """A login: the token and everything the login response carried with it."""

    token: str = field(repr=False)
    username: str
    obtained_at: float
    expires_at: float
    accounts: tuple[Account, ...] = ()
    customer_info: Mapping[str, Any] | None = None
    cards: tuple[Mapping[str, Any], ...] = ()
    update_availability: bool | None = None
    current_version: str | None = None
    current_version_url: str | None = None
    first_login: bool | None = None
    account_setup_required: bool | None = None

    @property
    def token_prefix(self) -> str:
        """Short prefix that is safe to print or log."""
        return self.token[:12] + "…"

    def is_expired(self, now: float) -> bool:
        return now >= self.expires_at

    @classmethod
    def from_response(cls, result: object, *, username: str, now: float) -> LoginResult:
        if not isinstance(result, Mapping) or not isinstance(result.get("token"), str):
            raise ApiError("login response has no token")
        token = result["token"]
        if not token:
            raise ApiError("login response has an empty token")
        raw_accounts = result.get("accounts")
        if raw_accounts is not None and not isinstance(raw_accounts, list):
            raise ApiError("login response has an accounts field that is not a list")
        customer_info = result.get("customerInfo")
        return cls(
            token=token,
            username=username,
            obtained_at=now,
            expires_at=now + (jwt_lifetime(token) or TOKEN_LIFETIME_SECONDS),
            accounts=tuple(Account.from_dict(item) for item in _objects(raw_accounts)),
            customer_info=customer_info if isinstance(customer_info, Mapping) else None,
            cards=_objects(result.get("cards")),
            update_availability=result.get("updateAvailability"),
            current_version=result.get("currentVersion"),
            current_version_url=result.get("currentVersionUrl"),
            first_login=result.get("firstLogin"),
            account_setup_required=result.get("accountSetupRequired"),
        )


@dataclass(frozen=True)
class Balance:
    """Result of ``account/source-balance`` (spec section 9). Amounts are in IRR."""

    raw: Mapping[str, Any] = field(repr=False)
    account_number: str | None = None
    balance: Any = None
    available_balance: Any = None
    balance_value: Any = None
    available_balance_value: Any = None
    last_balance_update_date_mill: int | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Balance:
        return cls(
            raw=raw,
            account_number=raw.get("accountNumber"),
            balance=money(raw.get("balance")),
            available_balance=money(raw.get("availableBalance")),
            balance_value=money(raw.get("balanceValue")),
            available_balance_value=money(raw.get("availableBalanceValue")),
            last_balance_update_date_mill=raw.get("lastBalanceUpdateDateMill"),
        )

    def to_dict(self) -> dict[str, Any]:
        return dict(self.raw)


@dataclass(frozen=True)
class TransactionPage:
    """Result of ``transaction/account`` (spec section 10).

    The specification describes the transaction fields only in prose, so each
    transaction is passed through as the JSON object the bank returned.
    """

    raw: Mapping[str, Any] = field(repr=False)
    account_number: str | None = None
    transactions: tuple[Mapping[str, Any], ...] = ()
    paging: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> TransactionPage:
        paging = raw.get("paging")
        return cls(
            raw=raw,
            account_number=raw.get("accountNumber"),
            transactions=_objects(raw.get("transactions")),
            paging=paging if isinstance(paging, Mapping) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        return dict(self.raw)
