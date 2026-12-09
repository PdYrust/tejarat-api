# Contributing

Thanks for helping. This is a small project with one rule that matters
more than the rest: the specification is the source of truth.

## Ground rules

- **Scope.** Only the four documented endpoints are implemented: key
  exchange, login, balance and statement. The specification lists other
  endpoint paths but states that their request and response formats are
  unknown. A new endpoint needs a specification for its format, not just
  its path.
- **No evasion.** Changes whose purpose is to make the client pass as the
  official app, defeat device checks, or hide that it is an unofficial
  client will not be accepted.
- **No credentials, tokens or personal data** in code, tests, issues or
  pull requests. Tests use a local mock and made-up values.
- **Minimal logins.** The client logs in again only when the token has
  expired or a call answers 401. A change that adds a login on any other
  path needs a very good reason.

## Setting up

```sh
git clone https://github.com/PdYrust/tejarat-api.git
cd tejarat-api
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
```

## Before you open a pull request

```sh
ruff check .
ruff format --check .
pytest
```

The tests run against a mock of the bank (`tests/mockbank.py`) and never
contact the real host. `tests/conftest.py` refuses any connection that is
not to a loopback address, so a test that forgets `base_url` fails rather
than reaching the bank. CI runs the same checks on Python 3.10 to 3.13.

If your change affects what is sent to the bank, say which section of the
specification it follows. If the specification is silent or wrong, say
what you observed instead: the response status, the code and the message
key, with no personal data.

## Reporting what the bank does

The specification was written from one analysis of one app version, and
the bank does not always behave as it says. Reports of a different
response are useful. Open an issue with the endpoint, the HTTP status,
`code`, `messageKey` and the app version the specification is based on.
