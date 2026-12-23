"""Reading a request: headers, the query string and the JSON body (§2.5, §7.0)."""

import json
import math
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any, Final, TypeVar, cast
from urllib.parse import parse_qsl

from pydantic import BaseModel, ValidationError

from tack_kit.errors import TackKitError

Receive = Callable[[], Awaitable[dict[str, Any]]]
M = TypeVar("M", bound=BaseModel)


class Headers:
    """A request's header lines, with names compared case-insensitively."""

    def __init__(self, raw: Iterable[tuple[bytes, bytes]]) -> None:
        self._lines: list[tuple[str, str]] = [
            (name.decode("latin-1").lower(), value.decode("latin-1"))
            for name, value in raw
        ]

    def get_all(self, name: str) -> list[str]:
        """Every line of a header, in order."""
        key = name.lower()
        return [value for line, value in self._lines if line == key]

    def get(self, name: str) -> str | None:
        """A header sent on exactly one line, or None when absent or repeated."""
        values = self.get_all(name)
        return values[0] if len(values) == 1 else None


_OWS: Final = " \t"


def single(headers: Headers, name: str) -> str | None:
    """A header read without the spaces and tabs at either end (§7.0).

    Raises:
        ValueError: The header is sent on more than one line.
    """
    values = headers.get_all(name)
    if len(values) > 1:
        raise ValueError(name)
    return values[0].strip(_OWS) if values else None


def parse_query(raw: bytes, allowed: Mapping[str, re.Pattern[str]]) -> dict[str, str]:
    """Parse a query string strictly (§7.0 Parameters).

    Args:
        raw: The query string as sent.
        allowed: The pattern of each parameter the route takes.

    Returns:
        The decoded values by name.

    Raises:
        TackKitError: `invalid_request` for an unknown, repeated or non-UTF-8
            parameter, or a value that breaks its pattern.
    """
    try:
        pairs = parse_qsl(
            raw.decode("latin-1"),
            keep_blank_values=True,
            encoding="utf-8",
            errors="strict",
        )
    except UnicodeDecodeError:
        raise TackKitError("invalid_request") from None
    values: dict[str, str] = {}
    for name, value in pairs:
        pattern = allowed.get(name)
        if pattern is None or name in values or pattern.fullmatch(value) is None:
            raise TackKitError("invalid_request")
        values[name] = value
    return values


def media_type_ok(values: list[str]) -> bool:
    """Whether `Content-Type` is `application/json`, at most with charset utf-8."""
    if len(values) != 1:
        return False
    kind, *parts = values[0].split(";")
    if kind.strip(_OWS).lower() != "application/json":
        return False
    params = [part.strip(_OWS) for part in parts if part.strip(_OWS)]
    if not params:
        return True
    if len(params) > 1:
        return False
    name, eq, value = params[0].partition("=")
    if not eq or name.lower() != "charset":
        return False
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value.lower() == "utf-8"


async def read_body(receive: Receive, headers: Headers, max_bytes: int) -> bytes:
    """Read a POST body, refusing one over the limit while it is read.

    Raises:
        TackKitError: `unsupported_media_type` for a wrong `Content-Type` or an
            empty body; `body_too_large` past `max_bytes`.
        ConnectionError: The client disconnected before the body ended.
    """
    if not media_type_ok(headers.get_all("content-type")):
        raise TackKitError("unsupported_media_type")
    length = headers.get("content-length")
    if (
        length is not None
        and length.isascii()
        and length.isdigit()
        and int(length) > max_bytes
    ):
        raise TackKitError("body_too_large")
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ConnectionError("the client went away")
        chunk = cast("bytes", message.get("body", b""))
        size += len(chunk)
        if size > max_bytes:
            raise TackKitError("body_too_large")
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    body = b"".join(chunks)
    if not body:
        raise TackKitError("unsupported_media_type")
    return body


def depth_ok(body: bytes, max_depth: int) -> bool:
    """Whether a JSON text nests objects and arrays at most `max_depth` deep.

    Strings are skipped with their escapes, so brackets inside them do not
    count. A malformed text may pass; the parser refuses it next.
    """
    depth = 0
    in_string = False
    escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):
            depth += 1
            if depth > max_depth:
                return False
        elif byte in (0x7D, 0x5D):
            depth -= 1
    return True


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _refuse_constant(name: str) -> Any:
    raise ValueError(name)


def _clean(value: object) -> None:
    pending: list[object] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            for key, inner in cast("dict[str, object]", item).items():
                _check_string(key)
                pending.append(inner)
        elif isinstance(item, list):
            pending.extend(cast("list[object]", item))
        elif isinstance(item, str):
            _check_string(item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("number")


def _check_string(text: str) -> None:
    if "\x00" in text:
        raise ValueError("NUL")


def compact_size(value: object) -> int:
    """The number of UTF-8 bytes of a parsed JSON value written compact (§2.5)."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def parse_json(body: bytes, model: type[M], max_depth: int) -> M:
    """Parse and validate a body that is within the size limit.

    Raises:
        TackKitError: `invalid_request` for anything that is not one valid
            instance of `model`.
    """
    if not depth_ok(body, max_depth):
        raise TackKitError("invalid_request")
    try:
        parsed = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_refuse_constant,
        )
        _clean(parsed)
        return model.model_validate_json(body)
    except (ValueError, ValidationError, RecursionError):
        raise TackKitError("invalid_request") from None
