# tejarat-api

[![CI](https://github.com/PdYrust/tejarat-api/actions/workflows/ci.yml/badge.svg)](https://github.com/PdYrust/tejarat-api/actions/workflows/ci.yml)

A Python client for the Tejarat Bank mobile-bank API: key exchange, login, account balance and statement, implemented from the bank's API specification document (APK 5.0.17.1).

> [!WARNING]
> Unofficial. Not affiliated with, endorsed by or supported by Tejarat Bank. It is built from reverse-engineered documentation of one app version and can break whenever the bank changes its API. I have not read the bank's terms of service and do not know whether it allows a third-party client; check before using it on your own account, because you are responsible for what happens there.

```
GET  authentication/exchange    →  RSA public key
POST authentication/login       →  token (JWT, 30 minutes) + accounts
POST account/source-balance     →  balance
POST transaction/account        →  statement
```

- **Exchange, login, balance and statement, exactly as specified.** RSA-OAEP-256 with MGF1-SHA-256, the EncData wrapper, all eight public headers, the two authenticated headers.
- **As few logins as possible.** The token is persisted and reused for its full 30 minutes. A login happens only when the token has expired or a call answers HTTP 401; the call is then retried once.
- **No credentials in code.** The username and password come from environment variables or a prompt, and only when a login is actually needed.
- **One DeviceId.** A random UUID generated once, stored in `~/.tejarat-device-id`, sent on every call.
- **Two ways to use it.** A Python library with a CLI, and a local HTTP server with `/balance` and `/transactions`.

## Requirements

- Python 3.10 or newer
- The [`cryptography`](https://cryptography.io/) package (RSA-OAEP)
- A network that can reach `mbt.tejaratbank.ir`. The host only answers from inside Iran (specification section 1).

## Installation

```sh
git clone https://github.com/PdYrust/tejarat-api.git
cd tejarat-api
python -m venv .venv && . .venv/bin/activate
pip install .
```

For development:

```sh
pip install -e '.[dev]'
ruff check . && ruff format --check .
pytest
```

## Testing safely

The test suite never contacts the bank. `tests/conftest.py` refuses any connection to an address that is not loopback, so a test that forgets `base_url` fails instead of sending a request to the real host. `tests/test_no_network.py` checks that guard and that no test builds a client on the default URL.

Run the tests only against the mock (`examples/run_mock_bank.py`) or the real suite. Do not point `--base-url` at the bank to "see what happens": every run that reaches login is a real login on your account.

## Credentials

Nothing is embedded in code. The client reads:

| Variable | Meaning | Default |
|---|---|---|
| `TEJARAT_USERNAME` | mobile-bank username | asked at the terminal |
| `TEJARAT_PASSWORD` | mobile-bank password | asked at the terminal, not echoed |
| `TEJARAT_ACCOUNT_NUMBER` | account number to use | the account marked default in the login |
| `TEJARAT_DEVICE_TYPE` | value of the `DeviceType` header | `Build.MANUFACTURER MODEL` on Android, else the host platform |
| `TEJARAT_OS_VERSION` | value of the `OSVer` header | `Build.VERSION.RELEASE` on Android, else the kernel release |
| `TEJARAT_DEVICE_ID_FILE` | path of the DeviceId file | `~/.tejarat-device-id` |
| `TEJARAT_SESSION_FILE` | path of the session file | `~/.tejarat-session.json` |

A missing username or password is asked for only at the moment a login is needed, so a run that reuses a stored token never prompts.

## Quick start

```sh
export TEJARAT_USERNAME='your-username'
export TEJARAT_PASSWORD='your-password'   # or omit both to be prompted

tejaratapi balance
tejaratapi transactions --page-size 20
tejaratapi logout
```

```
$ tejaratapi balance
account:           0001112223334
balance:           1,250,000
available balance: 1,200,000
```

`tejaratapi transactions --json` prints the bank's response unchanged. `tejaratapi logout` deletes the stored token; the DeviceId is kept.

Every command accepts `--base-url URL` to point the client at another API base URL. Without it the client talks to `https://mbt.tejaratbank.ir/api/`, so use it whenever you mean to reach a mock or a proxy. See [Trying it without the bank](#trying-it-without-the-bank).

## Library

```python
from tejaratapi import TejaratClient

with TejaratClient.from_env() as client:
    balance = client.balance()
    print(balance.balance, balance.available_balance)  # IRR

    page = client.transactions(page_size=20, page_number=0)
    for transaction in page.transactions:
        print(transaction["dateMill"], transaction["amount"], transaction["description"])
```

`client.balance()` and `client.transactions()` log in on first use and reuse the token afterwards. The examples in [`examples/`](examples/) cover a deposit-confirmation poll, the four endpoints one by one, and calling the HTTP server.

If you construct the client yourself, `credentials` is any callable returning `(username, password)`. Pass `username` too when you know it: a session file left by another user is then ignored rather than reused.

```python
client = TejaratClient(lambda: (username, password), username=username)
```

### What each call returns

`balance()` returns a `Balance` with `account_number`, `balance`, `available_balance`, `balance_value`, `available_balance_value` and `last_balance_update_date_mill`. `transactions()` returns a `TransactionPage` with `account_number`, `transactions` and `paging`. The specification names the fields of a transaction only in prose, so each transaction is the JSON object the bank sent. Every model also keeps the full response in `.raw` and returns it from `.to_dict()`.

**Amounts.** The specification shows amounts as plain numbers, and the bank sometimes sends them that way. On 2026-12-10 it sent them as objects, `{"amount": 135918, "type": "IRR"}`, for the balance of an account and for the `transactionAmount` and `balance` of a transaction. The models give you the number in both cases:

```python
from tejaratapi import money

balance.balance  # 1250000, or the number inside the object
balance.raw["balance"]  # exactly what the bank sent
money(balance.raw["balance"])
```

A transaction carries `transactionAmount` (the amount), `balance` (the balance after it), `dateMill`, `description`, `transactionType`, `actionType`, `documentNumber`, `branchCode`, `paymentIdentifiers` (a list), `transactionTypeDescription`, `retrievalReferenceNumber`, `accountNumber` and `orderNumber`. `--json` and `.to_dict()` always print what the bank sent, unchanged.

## HTTP server

```sh
tejaratapi-server                     # http://127.0.0.1:8765
tejaratapi-server --host 127.0.0.1 --port 9000
tejaratapi-server --base-url http://127.0.0.1:8800/api/
```

`--base-url` works as it does for the CLI; without it the server talks to the real bank.

| Endpoint | Returns |
|---|---|
| `GET /balance` | the result of `account/source-balance` |
| `GET /transactions` | one page of `transaction/account` |
| `GET /healthz` | `{"status": "ok"}`, without calling the bank |

`/transactions` accepts `page_size` (default 10, at least 1), `page` (default 0) and `filter_type` (default 0). A bad query is a 400. These are passed to the bank as `pageSize`, `pageNumber` and `filterType`; on 2026-12-10 the bank ignored them and returned the same 30 transactions for `page_size=5`, for `page_size=20` and for `page=1`.

```sh
curl -s http://127.0.0.1:8765/balance
curl -s 'http://127.0.0.1:8765/transactions?page_size=5'
```

```json
{
  "accountNumber": "0001112223334",
  "balance": {
    "amount": 1250000,
    "type": "IRR"
  },
  "availableBalance": {
    "amount": 1200000,
    "type": "IRR"
  },
  "lastBalanceUpdateDateMill": 1765310400000,
  "availableBalanceValue": 1200000,
  "balanceValue": 1250000
}
```

This is what the bank sent on 2026-12-10, passed through unchanged: `balance` and `availableBalance` are objects there, while `balanceValue` and `availableBalanceValue` are plain numbers. Read `balance.amount` when `balance` is an object, or use the library, which gives you the number either way.

One client serves every request, so the token is reused no matter how many requests arrive. A bank error is reported as a JSON `error` object: 502 for an error answer from the bank, 504 when the bank cannot be reached, 400 for a bad query.

The server has no access control of its own: anyone who can reach the port can read the account. It listens on loopback by default, and refuses to start on any other address unless a bearer token is set:

```sh
TEJARAT_SERVER_TOKEN='a-long-random-string' tejaratapi-server --host 0.0.0.0
curl -s -H 'Authorization: Bearer a-long-random-string' http://<server-address>:8765/balance
```

The token is sent in clear text, so put the server behind TLS before exposing it beyond a trusted network.

## How logins are kept to a minimum

The rules the client follows:

1. **Reuse the token.** It is kept in memory and in the session file (`~/.tejarat-session.json`, mode 0600) with the time it expires.
2. **Never log in per request.** While the token is valid, balance and statement are two requests and nothing else.
3. **Log in again only when the token has expired.** The lifetime is taken from the token's own `exp` and `iat` claims (1800 seconds in the live test), counted from the moment it was received. A token is treated as expired 30 seconds early so that it cannot die in transit.
4. **On HTTP 401, log in again and retry once.** A second 401 is raised as `AuthenticationError`.
5. **One login at a time.** Threads share one token. A lock file next to the session file keeps two processes from logging in at once; the one that waited uses the token the other one stored.

The session file is tied to the username (when known), the DeviceId and the API base URL. A session that belongs to another user, device or host is not reused.

A fresh session that needs the balance and the statement makes four requests: exchange, login, balance, statement. With a live token the same two calls make two.

## How the bank behaves

Things the bank did that the specification does not describe, seen from this client. Each one is handled as described here.

- **HTTP 406 covers several refusals.** The status is 406 and the code is 109995 for a decryption failure (`DECRYPTION_FAILED`), for a wrong username or password (`AVACAS_WRONG_USERNAME_OR_PASSWORD`) and for a repeated request (`DUPLICATED_REQUEST_DETECTED_TRY_AFTER_FIVE_SECOUNDS`). The `messageKey` tells them apart, so the client classifies by it: `DecryptionError`, `CredentialsError` and a plain `ApiError`. None of them is retried.
- **Identical requests sent at the same time are refused.** Five `tejaratapi balance` processes started together: one succeeded, four got `DUPLICATED_REQUEST_DETECTED_TRY_AFTER_FIVE_SECOUNDS`. Calls made one after another are fine, so wait a few seconds between them. `tejaratapi-server` sends its calls to the bank one at a time, so callers that arrive together are queued rather than refused.
- **The statement ignores the paging arguments.** `pageSize` and `pageNumber` made no difference: every call returned the same 30 transactions, the most recent ones. The client cannot fetch older ones.
- **Amounts are objects.** `{"amount": 135918, "type": "IRR"}` rather than the plain number the specification shows. The balance response sends both shapes side by side: `balance` and `availableBalance` as objects, `balanceValue` and `availableBalanceValue` as numbers. See [What each call returns](#what-each-call-returns).

## What is sent

Every call carries `Accept: application/json` and the eight public headers:

| Header | Value |
|---|---|
| `X-API-VERSION` | `2` |
| `Agent` | `ANDROID` |
| `DeviceType` | `<manufacturer> <model>` |
| `Signature` | the constant from the application |
| `AppVer` | `5.0.17.1` |
| `OSVer` | the Android release |
| `CommunicationChannel` | `REST` |
| `DeviceId` | the persisted UUID |

Balance and statement add `Authorization: Basic <token>` and `AppSessionId: UNTRUSTED_DEVICE`. A request with a body adds `Content-Type: application/json`.

The HTTP stack adds three standard headers of its own: `Host`, `Content-Length` on requests with a body, and `Accept-Encoding: identity`. They are the only headers on the wire that the specification does not list.

The login body has the two encrypted fields plus the seven flags of the specification. The username and the password are each encrypted as raw UTF-8 with RSA-OAEP-256 (MGF1-SHA-256, empty label) and wrapped as `{"v":1,"alg":"RSA-OAEP-256","kid":"signature","encr":"<base64>"}`.

The exchange key is fetched again for every login and used immediately; it is never cached or hardcoded. Redirects are not followed, so the encrypted body and the token are only ever sent to the configured base URL. TLS certificates are verified with the platform trust store.

## Errors

All errors derive from `tejaratapi.TejaratError`.

| Error | When |
|---|---|
| `TransportError` | no HTTP response: DNS, TLS, timeout, dropped connection (`is_timeout` tells a timeout apart) |
| `AuthenticationError` | HTTP 401, after the single retry on balance and statement |
| `CredentialsError` | the bank rejected the username or the password (`AVACAS_WRONG_USERNAME_OR_PASSWORD`) |
| `DecryptionError` | `DECRYPTION_FAILED` (specification section 11.1): the bank could not use the login it was sent |
| `ApiError` | any other non-2xx status or `resultStatus != 0`; `http_status`, `code`, `message_key` and `operation` say more |
| `ExchangeError`, `EncryptionError` | an unusable exchange key or a field that cannot be encrypted |
| `AccountSelectionError` | no account number to use |
| `StorageError` | the DeviceId or session file cannot be read or written (`path` and `reason` say which and why) |
| `ConfigurationError` | missing credentials, or the server started on a non-loopback address without a token |

A refusal is never retried: with the same inputs it fails again. Read `message_key` when the cause is not obvious, because HTTP 406 and code 109995 are shared by several of them.

## Project layout

```
tejaratapi/
  client.py       TejaratClient: the four endpoints and the token rules
  crypto.py       RSA-OAEP-256 encryption and the EncData wrapper
  headers.py      public and authenticated headers
  transport.py    JSON over HTTPS, no redirects, the response envelope
  storage.py      DeviceId, session file, cross-process lock
  models.py       KeyExchange, Account, LoginResult, Balance, TransactionPage
  constants.py    every value fixed by the specification
  errors.py       the TejaratError hierarchy
  cli.py          tejaratapi balance / transactions / logout
  server.py       tejaratapi-server
  __init__.py     the public names, re-exported
tests/            the test suite and mockbank.py, a mock of the four endpoints
examples/         quickstart, step by step, deposit poll, HTTP client, mock bank
```

The repository also has [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), [CHANGELOG.md](CHANGELOG.md) and the CI workflow in `.github/workflows/ci.yml`.

## Verification

The test suite runs the client and the server against a local mock of the bank that follows the specification: a real RSA key pair, RSA-OAEP decryption of both login fields, the response envelope, the header requirements and a 30-minute token. It covers the request bodies, the headers, token reuse and expiry, the 401 retry, the DeviceId and the error mapping. How to run it is in [Installation](#installation).

Against the real bank, from the machine this was written on:

- 2026-12-09, `GET authentication/exchange`: HTTP 200, `resultStatus: 0`, `alg: RSA-OAEP-256` and a 392-character RSA-2048 key, as section 4 of the specification describes.
- 2026-12-09, one unintended `POST authentication/login` with a made-up username and password: HTTP 406, `resultStatus: 1`, code `109995`, `messageKey` `AVACAS_WRONG_USERNAME_OR_PASSWORD`. The specification documents that status and code for `DECRYPTION_FAILED`; the bank uses them for other refusals too.
- 2026-12-10, with a real account: a real login, `POST transaction/account` and `POST account/source-balance`, each HTTP 200 with `resultStatus: 0`. One login served several runs of the CLI and a local `tejaratapi-server`; after the token expired the next run logged in again without asking anything. The bank returned 30 transactions and ignored `pageSize` and `pageNumber`. The DeviceId was one this machine had just generated; no DeviceId from a phone was needed.
- 2026-12-10, the HTTP 401 path: with a stored token whose signature had been altered, `POST account/source-balance` was answered in a way that made the client log in again and repeat the call once, and the balance came back. The whole thing took about a second and asked nothing. The client only does that for HTTP 401, so the refusal was a 401; the status line itself was not recorded.

## Trying it without the bank

`examples/run_mock_bank.py` serves a mock of the four endpoints on 127.0.0.1 that accepts any username and password. It lets you try the CLI, the examples and the server from a network that cannot reach Tejarat.

```sh
python examples/run_mock_bank.py --port 8800
```

```sh
export TEJARAT_USERNAME=anyone TEJARAT_PASSWORD=anything
tejaratapi --base-url http://127.0.0.1:8800/api/ balance
tejaratapi --base-url http://127.0.0.1:8800/api/ transactions
tejaratapi-server --base-url http://127.0.0.1:8800/api/ --port 8765 &
curl -s http://127.0.0.1:8765/balance
```

Run it from a checkout of the repository: it imports the mock from `tests/`.

## Scope

Only exchange, login, balance and statement are implemented, because only those four are specified with request and response schemas. The specification lists other endpoint paths (section 14) but states that their formats are unknown.

Two header values are platform stand-ins. `DeviceType` and `OSVer` come from the Android build on an Android device; elsewhere they are the host platform and kernel release. Set `TEJARAT_DEVICE_TYPE` and `TEJARAT_OS_VERSION` to send something specific.

## License

MIT, see [LICENSE](LICENSE). Security reports: see [SECURITY.md](SECURITY.md). To contribute: [CONTRIBUTING.md](CONTRIBUTING.md).
