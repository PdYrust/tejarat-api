"""Values fixed by the Tejarat Bank mobile-bank API specification (APK 5.0.17.1)."""

BASE_URL = "https://mbt.tejaratbank.ir/api/"

PATH_EXCHANGE = "authentication/exchange"
PATH_LOGIN = "authentication/login"
PATH_BALANCE = "account/source-balance"
PATH_TRANSACTIONS = "transaction/account"

# Public headers sent on every call (spec section 7).
HEADER_API_VERSION = "2"
HEADER_AGENT = "ANDROID"
HEADER_SIGNATURE = (
    "ag/bI9aiY4n2lY6C2BRTtg+hFGQmiZeAa1SqctGnlp+KGPfT2p8HCInPCey7oKUyHvxKn9eoLUOk0v6n2NqLnQ=="
)
HEADER_COMMUNICATION_CHANNEL = "REST"
APP_VERSION = "5.0.17.1"

# Headers added to authenticated calls (spec section 8).
AUTH_SCHEME = "Basic"
APP_SESSION_ID = "UNTRUSTED_DEVICE"

# EncData wrapper around every encrypted field (spec section 5.3).
ENC_VERSION = 1
ENC_ALG = "RSA-OAEP-256"
ENC_KID = "signature"

# LoginRequest booleans: the Kotlin defaults the app applies (spec section 6.1).
LOGIN_FLAGS = {
    "cardCustomerFlag": False,
    "customerInfoFlag": True,
    "sourceAccountBalanceFlag": True,
    "sourceAccountFlag": True,
    "sourceCardBalanceFlag": True,
    "sourceCardFlag": True,
    "rootedDevice": False,
}

# exp = iat + 1800 in the live test (spec section 6.2).
TOKEN_LIFETIME_SECONDS = 1800

RESULT_STATUS_SUCCESS = 0
DECRYPTION_FAILED_CODE = "109995"

# Statement request defaults (spec section 10).
DEFAULT_PAGE_SIZE = 10
DEFAULT_PAGE_NUMBER = 0
DEFAULT_FILTER_TYPE = 0

# The working test scripts used a 20-second timeout (spec section 1).
DEFAULT_TIMEOUT_SECONDS = 20.0

# The DeviceId file is the path used by the working test scripts (spec section 7).
DEFAULT_DEVICE_ID_PATH = "~/.tejarat-device-id"
DEFAULT_SESSION_PATH = "~/.tejarat-session.json"

ENV_USERNAME = "TEJARAT_USERNAME"
ENV_PASSWORD = "TEJARAT_PASSWORD"
ENV_ACCOUNT_NUMBER = "TEJARAT_ACCOUNT_NUMBER"
ENV_DEVICE_TYPE = "TEJARAT_DEVICE_TYPE"
ENV_OS_VERSION = "TEJARAT_OS_VERSION"
ENV_DEVICE_ID_PATH = "TEJARAT_DEVICE_ID_FILE"
ENV_SESSION_PATH = "TEJARAT_SESSION_FILE"
ENV_SERVER_TOKEN = "TEJARAT_SERVER_TOKEN"
