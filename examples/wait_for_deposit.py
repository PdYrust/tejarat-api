"""Deposit confirmation: poll the statement until a matching deposit appears.

Uses one client for the whole loop, so the token is reused for its full
30 minutes and a longer poll logs in again only when the token has expired
(or a call answers 401).

    export TEJARAT_USERNAME=...
    export TEJARAT_PASSWORD=...
    python examples/wait_for_deposit.py 500000 "order 4821"
"""

import json
import sys
import time

from tejaratapi import TejaratClient, TejaratError, money

POLL_SECONDS = 15
TIMEOUT_SECONDS = 30 * 60


def amount_of(transaction: dict) -> object:
    """The transaction amount: `transactionAmount` as the bank sends it, else `amount`."""
    return money(transaction.get("transactionAmount", transaction.get("amount")))


def searchable_text(transaction: dict) -> str:
    """Everything a marker could appear in: the texts and the payment identifiers."""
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


def matches(transaction: dict, amount: int, marker: str) -> bool:
    """A deposit of ``amount`` whose description or tracking fields carry ``marker``."""
    return amount_of(transaction) == amount and marker in searchable_text(transaction)


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(f"usage: {sys.argv[0]} AMOUNT MARKER")
    amount, marker = int(sys.argv[1]), sys.argv[2]
    seen: set[str] = set()
    deadline = time.monotonic() + TIMEOUT_SECONDS

    with TejaratClient.from_env() as client:
        while time.monotonic() < deadline:
            try:
                page = client.transactions(page_size=20)
            except TejaratError as exc:
                print(f"statement call failed, retrying: {exc}", file=sys.stderr)
                time.sleep(POLL_SECONDS)
                continue
            for transaction in page.transactions:
                # The specification names no unique transaction id, so a
                # deposit is reported once per document number and date.
                key = f"{transaction.get('documentNumber')}:{transaction.get('dateMill')}"
                if key in seen:
                    continue
                seen.add(key)
                if matches(transaction, amount, marker):
                    print("deposit confirmed:")
                    print(json.dumps(transaction, ensure_ascii=False, indent=2))
                    return
            print(f"not yet ({len(page.transactions)} transactions on this page)")
            time.sleep(POLL_SECONDS)
    raise SystemExit("timed out waiting for the deposit")


if __name__ == "__main__":
    main()
