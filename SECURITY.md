# Security

`tejaratapi` talks to a bank with your credentials. Please treat it with the
same care as the bank's own app.

## What the library stores

| File | Content | Permissions |
|---|---|---|
| `~/.tejarat-device-id` | a random UUID that identifies this device to the bank | `0600` |
| `~/.tejarat-session.json` | the login token, its expiry and the account list | `0600` |

Both paths can be changed with `TEJARAT_DEVICE_ID_FILE` and
`TEJARAT_SESSION_FILE`. Both files are replaced atomically. The token is
never printed in full and never appears in an error message, a `repr` or
a log line.

The username and password are never stored. They are asked for, or read
from `TEJARAT_USERNAME` and `TEJARAT_PASSWORD`, at the moment a login is
needed and are not kept afterwards.

To remove everything the library has stored:

```sh
tejaratapi logout              # deletes the session file, keeps the DeviceId
rm -f ~/.tejarat-device-id     # forgets the device; the next login is a new device
```

An empty `~/.tejarat-session.json.lock` may remain next to them. It is the
lock the processes use to avoid logging in at the same time; it holds no
data and can be deleted when nothing is running.

## What is sent to the bank

Only the four documented calls: key exchange, login, balance and statement.
The username and password are sent RSA-OAEP encrypted, to the configured
base URL only. Redirects are not followed. TLS certificates are verified.

## The local HTTP server

`tejaratapi-server` has no access control unless a bearer token is set.
Anyone who can reach its port can read the balance and the statement. It
listens on `127.0.0.1` by default and refuses any other address without
`TEJARAT_SERVER_TOKEN` or `--token`. The token travels in clear text over
plain HTTP: put the server behind TLS before exposing it to a network.

## Supported versions

This is an unofficial client built from reverse-engineered documentation.
The bank can change its API at any time. Only the latest commit on the
default branch is maintained.

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's
private vulnerability reporting on this repository ("Security" tab, then
"Report a vulnerability"). Include the version or commit, what you
observed, and how to reproduce it. Never include a real token, password,
account number or DeviceId in a report.

## Scope

In scope: anything that leaks a credential or a token, sends data to a
host other than the configured base URL, weakens TLS verification, lets
someone bypass the server's bearer token, or writes the state files so
that other users can read them.

Out of scope: the bank's own security, and the fact that an unofficial
client is distinguishable from the official app. This project does not try
to look like the official app and will not accept changes whose purpose is
to evade the bank's client or device checks.
