import itertools

import pytest
from pydantic_core import to_json

from tack_kit.contract import TextMessageContent
from tack_kit.contract.wire import MAX_SAFE_INTEGER
from tack_kit.log.sanitize import sanitize, split_text
from tack_kit.log.serialize import event_json, record_json

RECORD_MAX_BYTES = 65_536  # CONTRACT.md §2.7

HIGH = chr(0xD83D)
LOW = chr(0xDE00)
GRIN = chr(0x1F600)


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("plain", "plain"),
        ("a\x00b\x00", "ab"),
        (f"x{HIGH}y", "x\ufffdy"),
        (f"{LOW}{HIGH}", "\ufffd\ufffd"),
        (f"{HIGH}{LOW}", GRIN),
        (f"{GRIN}\u2028", f"{GRIN}\u2028"),
    ],
)
def test_sanitize_strips_nul_and_replaces_unpaired_surrogates(
    text: str, clean: str
) -> None:
    assert sanitize(text) == clean
    to_json(sanitize(text))


def _escaped_size(text: str) -> int:
    # Without the quotes.
    return len(to_json(text)) - 2


@pytest.mark.parametrize(
    "text",
    [
        "",
        "short",
        "a" * 70_000,
        GRIN * 20_000,
        "\x01" * 400,
        "\x01" * 12_000,
        "\x1f" * 400,
        " " * 2_000,
        "\b\f\r\t" * 500,
        '"' * 40_000,
        "\\" * 40_000,
        ('ab\x01"\\\n\u00e9\u2028' + GRIN) * 5_000,
    ],
)
def test_split_text_keeps_each_part_within_the_budget(text: str) -> None:
    budget = 1_000

    parts = split_text(text, budget_bytes=budget)

    assert "".join(parts) == text
    assert all(part and _escaped_size(part) <= budget for part in parts)
    # One more code point would not fit.
    for part, following in itertools.pairwise(parts):
        assert _escaped_size(part + following[0]) > budget


def test_split_text_refuses_a_budget_one_code_point_could_exceed() -> None:
    assert split_text("\x01", budget_bytes=6) == ["\x01"]
    with pytest.raises(ValueError, match="budget"):
        split_text("a", budget_bytes=5)


def _record_size(delta: str) -> int:
    # The largest envelope a delta can have.
    event = TextMessageContent(
        timestamp=MAX_SAFE_INTEGER, message_id="m" * 128, delta=delta
    )
    return len(record_json(MAX_SAFE_INTEGER, event_json(event)))


def test_a_split_delta_fits_in_one_record_at_worst() -> None:
    envelope = _record_size("a") - 1
    text = ('\x01"\\' + GRIN + "a") * 30_000

    parts = split_text(text, budget_bytes=RECORD_MAX_BYTES - envelope)

    assert len(parts) > 1
    assert all(_record_size(part) <= RECORD_MAX_BYTES for part in parts)
