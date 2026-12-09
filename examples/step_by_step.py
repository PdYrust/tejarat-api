"""The four endpoints one at a time, to see exactly what goes over the wire.

export TEJARAT_USERNAME=...
export TEJARAT_PASSWORD=...
python examples/step_by_step.py
"""

from tejaratapi import TejaratClient

with TejaratClient.from_env() as client:
    # 1. GET authentication/exchange: the bank's RSA public key.
    key_exchange, encryptor = client.exchange()
    print(f"exchange: alg={key_exchange.alg} key={key_exchange.key[:24]}…")

    # 2. POST authentication/login: both fields RSA-OAEP-256 encrypted.
    login = client.login()
    print(f"login: token={login.token_prefix} accounts={len(login.accounts)}")
    for account in login.accounts:
        print(f"  {account.account_number} default={account.is_default} title={account.title}")

    # 3. POST account/source-balance with Authorization: Basic <token>.
    balance = client.balance()
    print(f"balance: {balance.balance:,} IRR (available {balance.available_balance:,} IRR)")

    # 4. POST transaction/account with the same token.
    page = client.transactions(page_size=5)
    print(f"statement: {len(page.transactions)} transactions, paging={dict(page.paging)}")
