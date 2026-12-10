"""Minimal example: print the balance and the latest transactions.

Run it from a checkout of the repository::

    export TEJARAT_USERNAME=...
    export TEJARAT_PASSWORD=...     # or leave both unset to be prompted
    python examples/quickstart.py
"""

from tejaratapi import (
    AuthenticationError,
    CredentialsError,
    DecryptionError,
    TejaratClient,
    TejaratError,
)

# Optional: pin the account instead of using the one marked default.
ACCOUNT_NUMBER = None


def main() -> None:
    # from_env() reads TEJARAT_USERNAME / TEJARAT_PASSWORD and prompts for
    # whatever is missing. Nothing is asked for until a login is needed.
    with TejaratClient.from_env(account_number=ACCOUNT_NUMBER) as client:
        try:
            balance = client.balance()
            print(f"account:           {balance.account_number}")
            print(f"balance:           {balance.balance:,} IRR")
            print(f"available balance: {balance.available_balance:,} IRR")

            page = client.transactions()
            print(f"\n{len(page.transactions)} transactions:")
            for item in page.transactions:
                print(
                    f"  {item.get('dateMill')}  {item.get('amount'):>15}  {item.get('description')}"
                )

            # A second call reuses the token: no exchange, no login.
            again = client.balance()
            print(f"\nstill valid, balance: {again.balance:,} IRR")
        except CredentialsError as exc:
            raise SystemExit(f"the bank rejected the username or the password: {exc}") from exc
        except DecryptionError as exc:
            # DECRYPTION_FAILED. Retrying with the same inputs will not help.
            raise SystemExit(f"the bank could not use the login it was sent: {exc}") from exc
        except AuthenticationError as exc:
            # A 401 was retried once with a fresh login and failed again.
            raise SystemExit(f"the bank rejected the credentials or the token: {exc}") from exc
        except TejaratError as exc:
            raise SystemExit(f"error: {exc}") from exc


if __name__ == "__main__":
    main()
