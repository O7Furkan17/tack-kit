import pytest
from pydantic import JsonValue

from tack_kit.log.serialize import compact_size


@pytest.mark.parametrize(
    ("value", "size"),
    [
        # CONTRACT.md §2.5.
        ("\u00e9", 4),
        ("/", 3),
        ("\n", 4),
        ('"\\', 6),
        ("\x01", 8),
        ("\u2028", 5),
        ({"a": [1, True, None, "x"]}, len('{"a":[1,true,null,"x"]}')),
        ({}, 2),
    ],
)
def test_a_json_size_counts_compact_utf_8_bytes(value: JsonValue, size: int) -> None:
    assert compact_size(value) == size
