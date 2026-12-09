"""Tests for the command-line interface (tejaratapi.cli)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from tejaratapi import TejaratError
from tejaratapi.cli import main

from .mockbank import MockBank


@pytest.fixture
def bank() -> Iterator[MockBank]:
    with MockBank() as server:
        yield server


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A throwaway home so the CLI never touches the real ~/.tejarat-* files."""
    monkeypatch.setenv("HOME", str(tmp_path))
    files = {"device_id": tmp_path / "device-id", "session": tmp_path / "session.json"}
    monkeypatch.setenv("TEJARAT_DEVICE_ID_FILE", str(files["device_id"]))
    monkeypatch.setenv("TEJARAT_SESSION_FILE", str(files["session"]))
    monkeypatch.setenv("TEJARAT_DEVICE_TYPE", "TestMaker TestModel")
    monkeypatch.setenv("TEJARAT_OS_VERSION", "14")
    monkeypatch.delenv("TEJARAT_USERNAME", raising=False)
    monkeypatch.delenv("TEJARAT_PASSWORD", raising=False)
    return files


@pytest.fixture
def pointed(bank: MockBank, monkeypatch: pytest.MonkeyPatch) -> MockBank:
    monkeypatch.setenv("TEJARAT_USERNAME", "customer-1")
    monkeypatch.setenv("TEJARAT_PASSWORD", "s3cret-pass")
    return bank


def base(bank: MockBank) -> list[str]:
    return ["--base-url", bank.url]


def test_balance(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*base(bank), "balance"]) == 0
    out = capsys.readouterr().out
    assert "account:           0001112223334" in out
    assert "balance:           1,250,000" in out
    assert "available balance: 1,200,000" in out
    assert "s3cret-pass" not in out


def test_balance_json(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*base(bank), "balance", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["accountNumber"] == "0001112223334"
    assert body["balance"] == 1250000


def test_transactions(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*base(bank), "transactions"]) == 0
    out = capsys.readouterr().out
    assert "account:      0001112223334" in out
    assert "transactions: 1" in out
    assert "500,000" in out
    assert "deposit" in out


def test_transactions_options(bank: MockBank, state: dict[str, Path], pointed: MockBank) -> None:
    assert (
        main([*base(bank), "transactions", "--page-size", "25", "--page", "2", "--filter", "3"])
        == 0
    )
    body = bank.requests_for("transaction/account")[0]["body"]
    assert (body["pageSize"], body["pageNumber"], body["filterType"]) == (25, 2, 3)


def test_account_option(bank: MockBank, state: dict[str, Path], pointed: MockBank) -> None:
    assert main([*base(bank), "balance", "--account", "999"]) == 0
    assert bank.requests_for("account/source-balance")[0]["body"] == {"accountNumber": "999"}


def test_token_is_reused_between_runs(
    bank: MockBank, state: dict[str, Path], pointed: MockBank
) -> None:
    assert main([*base(bank), "balance"]) == 0
    assert main([*base(bank), "transactions"]) == 0
    assert len(bank.requests_for("authentication/login")) == 1
    assert len(bank.requests_for("authentication/exchange")) == 1


def test_prompts_for_a_missing_password_without_echoing(
    bank: MockBank,
    state: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TEJARAT_USERNAME", "typed-user")
    asked: list[str] = []

    def fake_getpass(label: str) -> str:
        asked.append(label)
        return "typed-pass"

    monkeypatch.setattr("tejaratapi.cli.getpass.getpass", fake_getpass)
    assert main([*base(bank), "balance"]) == 0
    assert asked == ["Tejarat password: "]
    assert bank.last_username == "typed-user"
    assert bank.last_password == "typed-pass"
    assert "typed-pass" not in capsys.readouterr().out


def test_logout_removes_the_session_and_keeps_the_device_id(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*base(bank), "balance"]) == 0
    capsys.readouterr()
    device_id = state["device_id"].read_text()
    assert main([*base(bank), "logout"]) == 0
    assert "logged out" in capsys.readouterr().out
    assert not state["session"].exists()
    assert state["device_id"].read_text() == device_id


def test_base_url_defaults_to_the_bank(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without --base-url the CLI talks to the bank of the specification."""
    from tejaratapi.client import TejaratClient

    seen: list[str] = []
    original = TejaratClient.from_env.__func__  # type: ignore[attr-defined]

    def spy(cls: type[TejaratClient], *args: object, **kwargs: object) -> object:
        seen.append(str(kwargs.get("base_url")))
        raise TejaratError("stop before any request")

    monkeypatch.setattr(TejaratClient, "from_env", classmethod(spy))
    assert main(["balance"]) == 1
    assert seen == ["None"]
    assert original is not None


def test_error_goes_to_stderr_with_exit_code_1(
    bank: MockBank,
    state: dict[str, Path],
    pointed: MockBank,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bank.faults.authenticated_result_status = 1
    assert main([*base(bank), "balance"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("error: balance: HTTP 200")
    assert "s3cret-pass" not in captured.err


def test_invalid_page_size_is_an_argparse_error(bank: MockBank, pointed: MockBank) -> None:
    with pytest.raises(SystemExit) as info:
        main([*base(bank), "transactions", "--page-size", "0"])
    assert info.value.code == 2


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit) as info:
        main([])
    assert info.value.code == 2


# The shapes the real bank returned on 2026-12-10 (values here are made up).
REAL_ROW = {
    "orderNumber": 0,
    "transactionAmount": {"amount": 4811000, "type": "IRR"},
    "balance": {"amount": 135918, "type": "IRR"},
    "dateMill": 1796738134000,
    "description": "sample transfer",
    "documentDescription": "sample",
    "transactionType": 0,
    "actionType": 0,
    "documentNumber": "1",
    "branchCode": 10570,
    "paymentIdentifiers": [],
    "transactionTypeDescription": "sample",
    "retrievalReferenceNumber": "282405",
    "accountNumber": "0001112223334",
}


def test_transactions_are_printed_with_the_banks_nested_amounts(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    """`transactionAmount` and `balance` are objects; the CLI prints their `amount`."""
    bank.faults.transactions_result = {
        "accountNumber": "0001112223334",
        "transactions": [REAL_ROW],
        "paging": {},
    }
    assert main([*base(bank), "transactions"]) == 0
    out = capsys.readouterr().out
    assert "4,811,000" in out
    assert "135,918" in out
    assert "{'amount'" not in out  # not the raw object
    assert "1796738134000" not in out  # the date is formatted
    assert "None" not in out


def test_transactions_with_another_currency_show_it(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    row = {**REAL_ROW, "transactionAmount": {"amount": 12, "type": "USD"}}
    bank.faults.transactions_result = {"transactions": [row], "paging": {}}
    assert main([*base(bank), "transactions"]) == 0
    assert "12 USD" in capsys.readouterr().out


def test_a_transaction_without_an_amount_prints_an_empty_cell(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    bank.faults.transactions_result = {"transactions": [{"description": "only text"}], "paging": {}}
    assert main([*base(bank), "transactions"]) == 0
    out = capsys.readouterr().out
    assert "only text" in out
    assert "None" not in out


def test_the_deposit_example_matches_the_banks_nested_amount() -> None:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "examples" / "wait_for_deposit.py"
    spec = importlib.util.spec_from_file_location("wait_for_deposit", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]

    assert module.matches(REAL_ROW, 4811000, "sample transfer")
    # The specification's flat shape: a plain `amount` and no `transactionAmount`.
    flat = {"amount": 7, "balance": 1, "description": "flat", "dateMill": 1}
    assert module.matches(flat, 7, "flat")
    assert not module.matches(flat, 8, "flat")
    assert not module.matches(REAL_ROW, 4811000, "not in any field")
    assert not module.matches(REAL_ROW, 1, "sample transfer")  # wrong amount
    assert module.amount_of({"transactionAmount": {"amount": 5}}) == 5
    assert module.amount_of({"amount": 6}) == 6
    assert module.amount_of({}) is None


def test_balance_is_printed_when_the_bank_sends_nested_amounts(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    """`account/source-balance` may send `balance` as an object, like the login's account does."""
    bank.faults.balance_result = {
        "accountNumber": "0001112223334",
        "balance": {"amount": 1250000, "type": "IRR"},
        "availableBalance": {"amount": 1200000, "type": "IRR"},
    }
    assert main([*base(bank), "balance"]) == 0
    out = capsys.readouterr().out
    assert "balance:           1,250,000" in out
    assert "available balance: 1,200,000" in out
    assert "{" not in out


def test_balance_json_keeps_the_banks_shape(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--json` prints what the bank sent, untouched."""
    result = {"accountNumber": "1", "balance": {"amount": 5, "type": "IRR"}}
    bank.faults.balance_result = result
    assert main([*base(bank), "balance", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == result
