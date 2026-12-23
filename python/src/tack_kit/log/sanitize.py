"""Prepares model-produced text for the log (CONTRACT.md §2.5, §2.7)."""

from typing import Final

# A control character written as `\u00XX`.
_MAX_ESCAPED_SIZE: Final = 6

# The bytes of each character that compact JSON escapes (§2.5).
_ESCAPED_SIZE: Final = dict.fromkeys(map(chr, range(0x20)), _MAX_ESCAPED_SIZE) | (
    dict.fromkeys('"\\\b\f\n\r\t', 2)
)


def sanitize(text: str) -> str:
    """Make a model-produced string safe to write.

    Removes NUL, joins surrogate pairs and replaces lone surrogates with U+FFFD.
    """
    paired = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return paired.replace("\x00", "")


def split_text(text: str, *, budget_bytes: int) -> list[str]:
    """Split sanitized text into parts that each fit the budget as JSON.

    A part's size includes its JSON escapes but not the quotes.

    Raises:
        ValueError: If the budget is below 6 bytes, the most one code point
            can take.
    """
    if budget_bytes < _MAX_ESCAPED_SIZE:
        raise ValueError(f"the budget must be at least {_MAX_ESCAPED_SIZE} bytes")
    if len(text) * _MAX_ESCAPED_SIZE <= budget_bytes:
        return [text] if text else []
    parts: list[str] = []
    start = 0
    size = 0
    for index, char in enumerate(text):
        char_size = _ESCAPED_SIZE.get(char) or len(char.encode())
        if size + char_size > budget_bytes:
            parts.append(text[start:index])
            start, size = index, 0
        size += char_size
    parts.append(text[start:])
    return parts
