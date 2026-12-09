"""Call the local server started with ``tejaratapi-server``.

tejaratapi-server &                     # 127.0.0.1:8765
python examples/http_client.py
TEJARAT_SERVER_TOKEN=secret python examples/http_client.py http://127.0.0.1:8765 secret
"""

import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
token = sys.argv[2] if len(sys.argv) > 2 else None


def get(path: str, **query: int) -> dict:
    url = base + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def amount(value):
    """A plain number, or the `amount` of {"amount": 135918, "type": "IRR"} as the bank sends it."""
    return value.get("amount") if isinstance(value, dict) else value


balance = get("/balance")
available = amount(balance["availableBalance"])
print(f"balance: {amount(balance['balance']):,} IRR (available {available:,} IRR)")

page = get("/transactions", page_size=5)
for transaction in page["transactions"]:
    # The bank sends the amount as `transactionAmount`; the specification names it `amount`.
    sent = transaction.get("transactionAmount", transaction.get("amount"))
    when = datetime.fromtimestamp(transaction["dateMill"] / 1000).strftime("%Y-%m-%d %H:%M")
    print(f"  {when}  {amount(sent):>15,}  {transaction.get('description')}")
