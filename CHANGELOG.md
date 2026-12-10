# Changelog

Notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- `TejaratClient` with `exchange()`, `login()`, `balance()` and
  `transactions()`: key exchange, RSA-OAEP-256 login, account balance and
  one page of the statement, as described by the specification of the
  mobile-bank API of app version 5.0.17.1.
- Token reuse: the token is stored with its expiry and used for its whole
  30-minute lifetime, by every call, thread and process. A new login is
  made only when the token has expired or a call answers HTTP 401, and the
  call is then retried once.
- A persisted `DeviceId` in `~/.tejarat-device-id`, sent on every call.
- Credentials from `TEJARAT_USERNAME` and `TEJARAT_PASSWORD`, or from a
  prompt at the moment a login is needed.
- `tejaratapi` command: `balance`, `transactions`, `logout`, with
  `--base-url` to point the client at another API base URL.
- `tejaratapi-server`: a local HTTP server with `/balance`,
  `/transactions` and `/healthz`. It listens on loopback unless a bearer
  token is configured.
- A mock of the four endpoints (`tests/mockbank.py` and
  `examples/run_mock_bank.py`) for tests and for trying the client without
  the bank.
- Amounts are read whether the bank sends a number or an object:
  `{"amount": 135918, "type": "IRR"}`, as it did on 2026-12-10.
  `Balance` and `Account` give the number, with `money()` and
  `currency()` for the raw values.
- `transaction_amount()` and `transaction_text()` for matching a deposit
  on a statement, used by `examples/wait_for_deposit.py`.
- `CredentialsError` for a rejected username or password.
- `tejaratapi-server` sends its calls to the bank one at a time, so
  callers that arrive together are queued instead of being refused by the
  bank as duplicates.
- `CredentialsError` for a login the bank refuses with
  `AVACAS_WRONG_USERNAME_OR_PASSWORD`. Refusals are told apart by their
  `messageKey`, since the bank answers HTTP 406 / 109995 for several.
- The command leaves quietly when its output is piped into a reader that
  stops early, such as `tejaratapi transactions | head -2`.

### Verified on a real account

On 2026-12-10, against the bank: login, balance, statement, reuse of one
token across runs of the CLI and the local server, an automatic new
login after the token expired, and the 401 path (a token the bank
refused, followed by one new login and one repeat of the call). The bank
sends amounts as objects, returns the 30 most recent transactions
whatever the paging arguments, and refuses identical requests that
arrive at the same time.

[Unreleased]: https://github.com/PdYrust/tejarat-api/commits/main
