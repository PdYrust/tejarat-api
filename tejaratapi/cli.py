"""Command-line interface: ``tejaratapi balance`` and ``tejaratapi transactions``.

Credentials come from ``TEJARAT_USERNAME`` / ``TEJARAT_PASSWORD`` or, when
either is missing, from a prompt at the terminal.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from collections.abc import Mapping, Sequence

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
from .models import Balance, TransactionPage, currency, money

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
    return _emit(result, as_json=args.json)


def _emit(result: Balance | TransactionPage, *, as_json: bool) -> int:
    """Print the result, and leave quietly if the reader of a pipe has gone.

    ``tejaratapi transactions | head -2`` closes the pipe after two lines.
    The work is done and the answer was sent, so that is not an error.
    """
    try:
        _print(result, as_json=as_json)
        sys.stdout.flush()
    except BrokenPipeError:
        # Python flushes stdout again at exit; point it away so that the
        # second failure is not reported as "Exception ignored".
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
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
        print(f"account:           {result.account_number or ''}")
        print(f"balance:           {_money(result.balance)}")
        print(f"available balance: {_money(result.available_balance)}")
        return
    print(f"account:      {result.account_number or ''}")
    print(f"transactions: {len(result.transactions)}")
    for item in result.transactions:
        print(_transaction_line(item))


def _transaction_line(item: object) -> str:
    if not isinstance(item, dict):
        return f"  {item}"
    return "  ".join(
        (
            _date(item.get("dateMill")),
            # The raw field, so that a currency other than IRR is printed too.
            _money(item.get("transactionAmount", item.get("amount"))).rjust(17),
            ("balance " + _money(item.get("balance"))).rjust(26),
            str(item.get("description", "")),
        )
    )


def _money(value: object) -> str:
    """Format an amount: a number, or ``{"amount": 135918, "type": "IRR"}`` as the bank sends it."""
    if value is None:
        return ""
    if isinstance(value, Mapping):
        kind = currency(value)
        text = _money(money(value))
        return f"{text} {kind}" if kind and kind != "IRR" else text
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _date(value: object) -> str:
    """Format the bank's ``dateMill`` (milliseconds since the epoch) as local time."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value / 1000))


if __name__ == "__main__":
    sys.exit(main())
