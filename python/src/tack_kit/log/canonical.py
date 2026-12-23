"""The meaning of a turn request, compared when a `clientTurnId` comes back.

Values count as equal when their RFC 8785 forms are (CONTRACT.md §7.4). Only the
hash is kept, so the bytes themselves need not be RFC 8785.
"""

import hashlib
import json
from collections.abc import Mapping

from pydantic import JsonValue


def _normalized(value: JsonValue) -> JsonValue:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _normalized(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalized(item) for item in value]
    return value


def _digest(fields: list[JsonValue]) -> str:
    # Sorted keys and ASCII escapes give equal values one spelling.
    text = json.dumps(
        _normalized(fields),
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _with_seconds(fields: list[JsonValue], max_seconds: int | None) -> str:
    # An absent duration differs from every number (§7.4), so it is left out
    # of the hashed list.
    return _digest(fields if max_seconds is None else [*fields, max_seconds])


def text_meaning(text: str, max_seconds: int | None = None) -> str:
    """The meaning hash of a typed turn; `max_seconds` as the request named it."""
    return _with_seconds([text], max_seconds)


def intent_meaning(
    intent: str, args: Mapping[str, JsonValue] | None, max_seconds: int | None = None
) -> str:
    """The meaning hash of an intent turn. An absent `args` counts as `{}`."""
    return _with_seconds([intent, dict(args or {})], max_seconds)


def answer_meaning(
    card_id: str,
    action: str,
    args: Mapping[str, JsonValue] | None,
    max_seconds: int | None = None,
) -> str:
    """The meaning hash of a card answer. An absent `args` counts as `{}`."""
    return _with_seconds([card_id, action, dict(args or {})], max_seconds)
