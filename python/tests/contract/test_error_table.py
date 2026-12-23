"""The server's error tables against CONTRACT.md §9.2 and §9.3."""

import re

import pytest
from contract_schema import CONTRACT_DIR

from tack_kit.errors import ERRORS, RUN_ERRORS, TackKitError, error_body


def _contract_table() -> dict[str, int]:
    # CONTRACT.md §9.2.
    text = (CONTRACT_DIR / "CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("### 9.2 HTTP error codes", 1)[1].split("\n### ", 1)[0]
    rows = re.findall(r"^\| `([a-z_]+)` +\| (\d{3}) ", section, flags=re.MULTILINE)
    return {code: int(status) for code, status in rows}


def test_the_table_has_every_contract_code_with_its_status() -> None:
    table = _contract_table()

    assert {code: spec.status for code, spec in ERRORS.items()} == table


@pytest.mark.parametrize("code", sorted(ERRORS))
def test_an_error_body_carries_the_code_and_a_fixed_message(code: str) -> None:
    error = TackKitError(code)
    body = error_body(error)

    assert (error.code, error.status) == (code, ERRORS[code].status)
    assert (body.code, body.message) == (code, ERRORS[code].message)
    # CONTRACT.md §9.1.
    assert body.retryable is None
    assert "retryable" not in body.model_dump_json()


def test_an_internal_error_says_only_what_the_contract_says() -> None:
    assert error_body(TackKitError("internal")).message == "Something went wrong."


def test_an_unknown_code_is_a_programming_error() -> None:
    with pytest.raises(ValueError, match="unknown"):
        TackKitError("no_such_code")


def test_the_run_errors_are_the_librarys_codes() -> None:
    # CONTRACT.md §9.3.
    text = (CONTRACT_DIR / "CONTRACT.md").read_text(encoding="utf-8")
    section = text.split("### 9.3 `RUN_ERROR` codes", 1)[1].split("\n### ", 1)[0]
    codes = re.findall(r"^\| `([a-z_]+)` +\| true ", section, flags=re.MULTILINE)

    assert sorted(RUN_ERRORS) == sorted(codes)
    assert len(codes) == 3
