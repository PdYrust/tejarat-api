"""Command-line interface: ``tejaratapi balance`` and ``tejaratapi transactions``.

Credentials come from ``TEJARAT_USERNAME`` / ``TEJARAT_PASSWORD`` or, when
either is missing, from a prompt at the terminal.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Sequence

from . import __version__
from .client import TejaratClient
from .constants import (
    BASE_URL,
    DEFAULT_FILTER_TYPE,
    DEFAULT_PAGE_NUMBER,
    DEFAULT_PAGE_SIZE,
    ENV_ACCOUNT_NUMBER,
    ENV_PASSWORD,
    ENV_USERNAME,
)
from .errors import TejaratError
from .models import Balance, TransactionPage

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tejaratapi",
        description="Balance and statement of a Tejarat Bank account.",
        epilog=(
            f"credentials: {ENV_USERNAME} and {ENV_PASSWORD}, or a prompt when either is unset"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help=f"API base URL, for a mock or a proxy (default: {BASE_URL})",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    balance = commands.add_parser("balance", help="print the account balance")
    _options(balance)

    transactions = commands.add_parser("transactions", help="print the account statement")
    _options(transactions)
    transactions.add_argument(
        "--page-size",
        type=_positive_int,
        default=DEFAULT_PAGE_SIZE,
        help=f"transactions per page (default: {DEFAULT_PAGE_SIZE})",
    )
    transactions.add_argument(
        "--page",
        type=int,
        default=DEFAULT_PAGE_NUMBER,
        help=f"page number, starting at 0 (default: {DEFAULT_PAGE_NUMBER})",
    )
    transactions.add_argument(
        "--filter",
        dest="filter_type",
        type=int,
        default=DEFAULT_FILTER_TYPE,
        help=f"filter type sent to the bank (default: {DEFAULT_FILTER_TYPE})",
    )

    logout = commands.add_parser("logout", help="forget the stored token (the DeviceId is kept)")
    _options(logout)
    return parser


def _options(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--account",
        metavar="NUMBER",
        help=f"account number to use (default: {ENV_ACCOUNT_NUMBER}, else the login's account)",
    )
    command.add_argument("--json", action="store_true", help="print the bank's response as JSON")


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        client = TejaratClient.from_env(prompt=_prompt, base_url=args.base_url)
        if args.command == "logout":
            client.logout()
            print("logged out: the stored token was removed")
            return 0
        result: Balance | TransactionPage
        if args.command == "balance":
            result = client.balance(args.account)
        else:
            result = client.transactions(
                args.account,
                page_size=args.page_size,
                page_number=args.page,
                filter_type=args.filter_type,
            )
    except TejaratError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("cancelled", file=sys.stderr)
        return 130
    _print(result, as_json=args.json)
    return 0


def _prompt(label: str) -> str:
    """Ask for a value at the terminal; the password is not echoed."""
    if label.endswith("password: "):
        return getpass.getpass(label)
    return input(label)


def _print(result: Balance | TransactionPage, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return
    if isinstance(result, Balance):
        print(f"account:           {result.account_number}")
        print(f"balance:           {_amount(result.balance)}")
        print(f"available balance: {_amount(result.available_balance)}")
        return
    print(f"account:      {result.account_number}")
    print(f"transactions: {len(result.transactions)}")
    for item in result.transactions:
        print(_transaction_line(item))


def _transaction_line(item: object) -> str:
    if not isinstance(item, dict):
        return f"  {item}"
    return "  ".join(
        (
            str(item.get("dateMill", "")),
            _amount(item.get("amount")).rjust(15),
            ("balance " + _amount(item.get("balance"))).rjust(24),
            str(item.get("description", "")),
        )
    )


def _amount(value: object) -> str:
    return f"{value:,}" if isinstance(value, int) and not isinstance(value, bool) else str(value)


if __name__ == "__main__":
    sys.exit(main())
