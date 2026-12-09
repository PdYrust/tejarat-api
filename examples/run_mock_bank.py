"""Start a mock of the four Tejarat endpoints on 127.0.0.1 for manual runs.

It lets you try the CLI, the examples and the server without reaching the
bank. Any username and password are accepted.

    python examples/run_mock_bank.py            # listens on 127.0.0.1:8800
    python examples/run_mock_bank.py --port 9000

Then point a client at the printed URL, for example::

    from tejaratapi import TejaratClient

    client = TejaratClient.from_env(base_url="http://127.0.0.1:8800/api/")
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.mockbank import MockBank  # noqa: E402


def _attach_log(bank: MockBank, path: str) -> None:
    """Record every request the mock answers as one JSON line in ``path``.

    Bodies are reduced to their field names and credential-bearing headers to
    a marker, so the log can be shared without leaking a password or token.
    """
    import json
    import threading

    original = bank._record
    write_lock = threading.Lock()

    def record(request_path: str, headers: dict[str, str], body: object) -> None:
        original(request_path, headers, body)
        entry = {
            "path": request_path,
            "fields": sorted(body) if isinstance(body, dict) else None,
            "authorization": _scheme(headers.get("Authorization")),
            "appSessionId": headers.get("AppSessionId"),
            "deviceId": headers.get("DeviceId"),
        }
        with write_lock, open(path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry) + "\n")

    bank._record = record  # type: ignore[method-assign]


def _scheme(value: str | None) -> str | None:
    if not value:
        return None
    scheme = value.split(" ", 1)[0]
    return scheme if scheme in ("Basic", "Bearer", "Auth-Token") else "other"


parser = argparse.ArgumentParser(description="Serve a mock of the Tejarat API on 127.0.0.1.")
parser.add_argument("--port", type=int, default=8800, help="port to listen on (default: 8800)")
parser.add_argument(
    "--log",
    metavar="FILE",
    help="append one JSON line per request received (method, path, header names)",
)
args = parser.parse_args()

bank = MockBank(port=args.port)
if args.log:
    _attach_log(bank, args.log)
print(f"mock bank listening on {bank.url} (any username and password are accepted)", flush=True)
try:
    bank.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    bank.close()
