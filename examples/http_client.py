"""Call the local server started with ``tejaratapi-server``.

tejaratapi-server &                     # 127.0.0.1:8765
python examples/http_client.py
TEJARAT_SERVER_TOKEN=secret python examples/http_client.py http://127.0.0.1:8765 secret
"""

import json
import sys
import urllib.parse
import urllib.request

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


balance = get("/balance")
print(f"balance: {balance['balance']:,} IRR (available {balance['availableBalance']:,} IRR)")

page = get("/transactions", page_size=5)
for transaction in page["transactions"]:
    when = transaction.get("dateMill")
    amount = f"{transaction.get('amount'):>15}"
    print(f"  {when}  {amount}  {transaction.get('description')}")
