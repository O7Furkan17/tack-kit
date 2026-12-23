"""Base model and shared field types for everything on the wire."""

import math
from typing import Annotated, Any, Final, Literal, Self, TypeVar, cast, get_origin

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationInfo,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic.config import ExtraValues

CONTRACT_VERSION: Final = "0.1.0"
"""The wire contract version this package implements."""

MAX_SAFE_INTEGER: Final = 2**53 - 1
"""The largest integer that survives a round trip through a JavaScript number."""

_T = TypeVar("_T")


def _is_none(value: object) -> bool:
    return value is None


def _reject_json_null(value: object, info: ValidationInfo) -> object:
    # None means absent in Python, but a JSON null is a wrong type.
    if value is None and info.mode == "json":
        raise ValueError("an optional field is left out, never null")
    return value


# Each field writes its own `= None`, which type checkers need to see.
Opt = Annotated[
    _T | None,
    BeforeValidator(_reject_json_null),
    Field(exclude_if=_is_none),
]
"""An optional wire field: left out when it has no value, never null on the wire.

Declare it with a `None` default: `label: Opt[str] = None`.
"""

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
"""A server-minted opaque id: conversation, turn, message, tool call or card."""

ClientTurnId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")]
"""The idempotency key a client creates once per user action."""


def _whole_number_to_int(value: object) -> object:
    # JSON does not tell 1 from 1.0 (CONTRACT.md §2.4), but strict mode does.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


WholeNumber: Final = BeforeValidator(_whole_number_to_int)
"""Metadata for every integer field: a JSON number with a whole value, such as
`5.0`, counts as an integer.

Write it after the field's `Field(ge=..., le=...)`: placed before, it hides the
bounds from the generated schema.
"""

Ms = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER), WholeNumber]
"""Milliseconds since the Unix epoch, UTC."""

_NAME_PATTERN: Final = r"^[a-z][a-z0-9_.-]{0,63}$"

Name = Annotated[str, Field(pattern=_NAME_PATTERN)]
"""An app-defined name: intent or capability id."""

CardKind = Annotated[
    str,
    Field(
        pattern=_NAME_PATTERN,
        json_schema_extra={"not": {"pattern": r"^tack-kit\."}},
    ),
]
"""An app-defined card kind. The `tack-kit.` prefix is reserved.

Validation does not read the schema's extra keywords, so a model that uses this
type also rejects the reserved prefix in a validator.
"""

ActionId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
"""The id of a card action, unique within its card."""

Code = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
"""A machine-readable error code."""

Scope = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
"""The app-chosen string that keeps chat surfaces apart."""

Version = Annotated[
    str,
    Field(
        pattern=r"^(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})$"
    ),
]
"""A contract version string, MAJOR.MINOR.PATCH.

Each part has at most 15 digits, so a JavaScript reader holds it exactly.
"""


def _check_json_numbers(value: _T) -> _T:
    # Pydantic lets NaN and an overflowing 1e400 through. A loop, because deep
    # values would exhaust the stack.
    pending: list[object] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(cast("dict[str, object]", item).values())
        elif isinstance(item, list):
            pending.extend(cast("list[object]", item))
        elif isinstance(item, float) and not math.isfinite(item):
            raise ValueError("a JSON number must be finite")
        elif (
            isinstance(item, int | float)
            and not isinstance(item, bool)
            and item == int(item)
            and abs(item) > MAX_SAFE_INTEGER
        ):
            # JavaScript cannot hold a larger one exactly.
            raise ValueError("a whole JSON number must be within 2^53 - 1")
    return value


WireJson = Annotated[JsonValue, AfterValidator(_check_json_numbers)]
"""App-owned JSON: any JSON value with finite numbers and safe integers."""

JsonObject = Annotated[dict[str, JsonValue], AfterValidator(_check_json_numbers)]
"""An app-owned JSON object, opaque to the contract. Numbers follow `WireJson`."""

TURN_TEXT_MAX_CHARS: Final = 4000
"""The longest typed text a turn may carry, in code points."""

# Regex engines disagree on `\s`: Unicode White_Space plus U+FEFF.
_NOT_ONLY_WHITESPACE: Final = (
    r"[^\t\n\u000B\f\r \u0085\u00A0\u1680\u2000-\u200A\u2028\u2029\u202F\u205F"
    r"\u3000\uFEFF]"
)

TURN_SECONDS_MAX: Final = 86_400
"""The longest duration any run may have, in seconds (CONTRACT.md §2.7)."""

TurnSeconds = Annotated[int, Field(ge=1, le=TURN_SECONDS_MAX), WholeNumber]
"""A run's duration in whole seconds (CONTRACT.md §4.1)."""

TurnText = Annotated[
    str,
    Field(min_length=1, max_length=TURN_TEXT_MAX_CHARS, pattern=_NOT_ONLY_WHITESPACE),
]
"""The text a user typed for a turn: bounded and not whitespace only."""


class WireModel(BaseModel):
    """Base of every wire model: closed, strict, immutable, camelCase on the wire.

    `model_validate_json` accepts only the wire names; Python code builds models with
    the snake_case names.
    """

    model_config = ConfigDict(
        strict=True,
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        extra="forbid",
        frozen=True,
    )

    @model_validator(mode="before")
    @classmethod
    def _require_literals_in_json(cls, data: object, info: ValidationInfo) -> object:
        # The schema requires literal fields such as `type`, despite their default.
        if info.mode == "json":
            cls._check_literals_present(data)
        return data

    @classmethod
    def _check_literals_present(cls, data: object) -> None:
        if not isinstance(data, dict):
            return
        present = cast("dict[str, object]", data).keys()
        missing = [
            field.alias or name
            for name, field in cls.model_fields.items()
            if get_origin(field.annotation) is Literal
            and not field.is_required()
            and (field.alias or name) not in present
        ]
        if missing:
            raise ValueError(f"missing wire field(s): {', '.join(missing)}")

    @classmethod
    def model_validate_json(
        cls,
        json_data: str | bytes | bytearray,
        *,
        strict: bool | None = None,
        extra: ExtraValues | None = None,
        context: Any | None = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Self:
        """Parse wire JSON, accepting only the camelCase wire names by default.

        Raises:
            pydantic.ValidationError: If the JSON is not a valid instance.
        """
        # The config accepts field names for Python callers; the wire must not.
        if by_name is None:
            by_name = by_alias is False
        return super().model_validate_json(
            json_data,
            strict=strict,
            extra=extra,
            context=context,
            by_alias=by_alias,
            by_name=by_name,
        )
