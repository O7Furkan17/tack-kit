"""Validators for contract.schema.json that read patterns as ECMA-262 does."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema.protocols import Validator

CONTRACT_DIR = Path(__file__).resolve().parents[3] / "contract"
SCHEMA: dict[str, Any] = json.loads(
    (CONTRACT_DIR / "schema/contract.schema.json").read_text(encoding="utf-8")
)

_TRAILING_ANCHOR = re.compile(r"(?<!\\)\$\Z")


def _ecma_pattern(
    validator: Validator, pattern: str, instance: object, schema: object
) -> Iterator[ValidationError]:
    # Python's `$` also matches before a final newline; ECMA-262's does not.
    if "$" in _TRAILING_ANCHOR.sub("", pattern):
        raise ValueError(f"pattern uses $ other than as its end anchor: {pattern}")
    anchored = _TRAILING_ANCHOR.sub(r"\\Z", pattern)
    if isinstance(instance, str) and re.search(anchored, instance) is None:
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


_EcmaValidator = cast(
    "type[Validator]",
    validators.extend(  # pyright: ignore[reportUnknownMemberType]
        Draft202012Validator, {"pattern": _ecma_pattern}
    ),
)


def schema_validator(definition: str) -> Validator:
    """Return a validator for one definition whose patterns follow ECMA-262."""
    return _EcmaValidator(
        {
            "$schema": SCHEMA["$schema"],
            "$id": SCHEMA["$id"],
            "$defs": SCHEMA["$defs"],
            "$ref": f"#/$defs/{definition}",
        }
    )
