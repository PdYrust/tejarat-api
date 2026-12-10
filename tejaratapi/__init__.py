"""Python client for the Tejarat Bank mobile-bank API.

Implements the four endpoints of the specification::

    from tejaratapi import TejaratClient

    with TejaratClient.from_env() as client:
        print(client.balance().available_balance)
        for transaction in client.transactions().transactions:
            print(transaction["dateMill"], transaction["amount"])

Credentials are read from ``TEJARAT_USERNAME`` / ``TEJARAT_PASSWORD`` or asked
for at the terminal, only when a login is needed. The token is reused for its
full 30-minute lifetime.
"""

from .client import TejaratClient, select_account
from .constants import (
    APP_SESSION_ID,
    APP_VERSION,
    AUTH_SCHEME,
    BASE_URL,
    DECRYPTION_FAILED_CODE,
    ENC_ALG,
    ENC_KID,
    ENC_VERSION,
    TOKEN_LIFETIME_SECONDS,
)
from .crypto import Encryptor
from .errors import (
    AccountSelectionError,
    ApiError,
    AuthenticationError,
    ConfigurationError,
    CredentialsError,
    DecryptionError,
    EncryptionError,
    ExchangeError,
    StorageError,
    TejaratError,
    TransportError,
)
from .headers import authenticated_headers, public_headers
from .models import (
    Account,
    Balance,
    KeyExchange,
    LoginResult,
    TransactionPage,
    currency,
    money,
    transaction_amount,
    transaction_text,
)
from .transport import HttpClient, HttpResponse

__version__ = "0.1.0"

__all__ = [
    "APP_SESSION_ID",
    "APP_VERSION",
    "AUTH_SCHEME",
    "Account",
    "AccountSelectionError",
    "ApiError",
    "AuthenticationError",
    "BASE_URL",
    "Balance",
    "ConfigurationError",
    "CredentialsError",
    "DECRYPTION_FAILED_CODE",
    "DecryptionError",
    "ENC_ALG",
    "ENC_KID",
    "ENC_VERSION",
    "EncryptionError",
    "Encryptor",
    "ExchangeError",
    "HttpClient",
    "HttpResponse",
    "KeyExchange",
    "LoginResult",
    "currency",
    "StorageError",
    "TOKEN_LIFETIME_SECONDS",
    "TejaratClient",
    "TejaratError",
    "TransactionPage",
    "TransportError",
    "__version__",
    "authenticated_headers",
    "public_headers",
    "money",
    "select_account",
    "transaction_amount",
    "transaction_text",
]
