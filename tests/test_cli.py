"""Tests for the command-line interface (tejaratapi.cli)."""

from __future__ import annotations

import json
import os
import shutil
import sys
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
    "dateMill": 1765310700000,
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
    assert "1765310700000" not in out  # the date is formatted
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


def test_a_deposit_is_matched_on_the_amount_and_a_reference() -> None:
    """`transaction_amount` and `transaction_text` read both shapes the bank may send."""
    from tejaratapi import transaction_amount, transaction_text

    assert transaction_amount(REAL_ROW) == 4811000
    assert "sample transfer" in transaction_text(REAL_ROW)
    assert "not in any field" not in transaction_text(REAL_ROW)
    # The specification's flat shape: a plain `amount` and no `transactionAmount`.
    flat = {"amount": 7, "balance": 1, "description": "flat", "dateMill": 1}
    assert transaction_amount(flat) == 7
    assert transaction_amount({}) is None
    assert transaction_amount({"transactionAmount": {"amount": 5, "type": "IRR"}}) == 5
    # The tracking fields are searched too.
    with_identifier = {**REAL_ROW, "paymentIdentifiers": [{"id": "PID-77"}]}
    assert "PID-77" in transaction_text(with_identifier)
    assert "282405" in transaction_text(REAL_ROW)  # retrieval reference number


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


def test_a_closed_pipe_is_a_quiet_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_emit` returns 0 and reports nothing when the reader has gone."""
    from tejaratapi.cli import _emit
    from tejaratapi.models import Balance

    class Closed:
        def write(self, text: str) -> int:
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

        def fileno(self) -> int:
            return 1

    pointed_away: list[tuple[int, int]] = []
    monkeypatch.setattr(sys, "stdout", Closed())
    monkeypatch.setattr(os, "open", lambda *args, **kwargs: 99)
    monkeypatch.setattr(os, "dup2", lambda fd, fd2: pointed_away.append((fd, fd2)))
    assert _emit(Balance.from_dict({"balance": 1}), as_json=False) == 0
    assert pointed_away == [(99, 1)]  # stdout now points at devnull, so exit cannot fail again


@pytest.mark.skipif(shutil.which("bash") is None, reason="the test runs the CLI through bash")
def test_a_closed_pipe_in_a_real_subprocess(bank: MockBank, state: dict[str, Path]) -> None:
    """The real CLI, its stdout piped into a reader that stops after one line."""
    import subprocess
    import sys

    env = {key: value for key, value in os.environ.items() if not key.startswith("TEJARAT_")} | {
        "TEJARAT_USERNAME": "customer-1",
        "TEJARAT_PASSWORD": "s3cret-pass",
        "TEJARAT_DEVICE_ID_FILE": str(state["device_id"]),
        "TEJARAT_SESSION_FILE": str(state["session"]),
        "TEJARAT_DEVICE_TYPE": "TestMaker TestModel",
        "TEJARAT_OS_VERSION": "14",
    }
    # `head -1` reads one line and exits, closing the pipe while the CLI is still writing.
    shell = (
        f'"{sys.executable}" -m tejaratapi.cli --base-url "{bank.url}" transactions --json'
        ' 2>"$STDERR_FILE" | head -1 >"$OUT_FILE"; echo "cli=${PIPESTATUS[0]}" >"$STATUS_FILE"'
    )
    stderr_file, out_file, status_file = (
        state["device_id"].parent / name for name in ("stderr.txt", "out.txt", "status.txt")
    )
    result = subprocess.run(
        ["bash", "-c", shell],
        env=env
        | {
            "STDERR_FILE": str(stderr_file),
            "OUT_FILE": str(out_file),
            "STATUS_FILE": str(status_file),
        },
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    cli_status = status_file.read_text().strip()
    assert cli_status == "cli=0", (cli_status, stderr_file.read_text())
    assert b"Exception ignored" not in stderr_file.read_bytes()
    assert b"BrokenPipeError" not in stderr_file.read_bytes()
    assert out_file.read_bytes().startswith(b"{")


def test_a_corrupted_stored_token_leads_to_one_new_login(
    bank: MockBank, state: dict[str, Path], pointed: MockBank, capsys: pytest.CaptureFixture[str]
) -> None:
    """A token the bank refuses (HTTP 401) is replaced without a prompt.

    This is the test done by hand on the real bank on 2026-12-10: alter
    the signature of the stored token, run `balance`, and the client logs
    in again and repeats the call once.
    """
    assert main([*base(bank), "balance"]) == 0
    capsys.readouterr()
    stored = json.loads(state["session"].read_text(encoding="utf-8"))
    head, payload, signature = stored["token"].split(".")
    altered = ("A" if signature[-1] != "A" else "B") + signature[1:]
    stored["token"] = ".".join((head, payload, altered))
    state["session"].write_text(json.dumps(stored), encoding="utf-8")
    logins_before = len(bank.requests_for("authentication/login"))

    assert main([*base(bank), "balance"]) == 0
    out = capsys.readouterr().out
    assert "balance:           1,250,000" in out
    assert len(bank.requests_for("authentication/login")) == logins_before + 1
    refused, retried = bank.requests_for("account/source-balance")[-2:]
    assert refused["headers"]["Authorization"].endswith("." + altered)
    assert not retried["headers"]["Authorization"].endswith("." + altered)
    # The stored token is the new one, never the altered one.
    fresh = json.loads(state["session"].read_text(encoding="utf-8"))
    assert fresh["token"] != stored["token"]
