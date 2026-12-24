"""Generate `contract/schema/contract.schema.json` from the wire models.

Run `python -m tack_kit.contract.export` to write the schema, or add `--check`
to fail when the committed file is out of date.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, cast

from pydantic import TypeAdapter
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from tack_kit.contract import (
    CONTRACT_VERSION,
    ActivitySnapshot,
    AnswerCard,
    AnsweredCard,
    CancelResult,
    Capability,
    CapabilityList,
    CardAction,
    CardActionRole,
    CardContent,
    CardSource,
    ChatEvent,
    Conversation,
    ConversationArchivedValue,
    ConversationList,
    CreateConversation,
    Custom,
    EmptyBody,
    ErrorBody,
    EventRecord,
    EventsPage,
    ExpiredCard,
    Health,
    IntentSource,
    Limits,
    MessageRole,
    OpenCard,
    RunError,
    RunErrorInfo,
    RunErrorMeta,
    RunFinished,
    RunInfo,
    RunOutcome,
    RunStarted,
    RunStartedMeta,
    SendNowResult,
    ServerInfo,
    ServerSource,
    SubmitIntent,
    SubmitTurn,
    TailPage,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
    TextSource,
    ToolCallEnd,
    ToolCallResult,
    ToolCallStart,
    TurnAccepted,
    TurnDequeuedValue,
    TurnQueuedValue,
    TurnSentNowValue,
    TurnStatus,
)
from tack_kit.contract.wire import MAX_SAFE_INTEGER

# Explicit, so that types nothing references are exported too.
_ROOTS: Final[Sequence[Any]] = (
    EventRecord,
    ChatEvent,
    RunStarted,
    RunFinished,
    RunError,
    TextMessageStart,
    TextMessageContent,
    TextMessageEnd,
    ToolCallStart,
    ToolCallEnd,
    ToolCallResult,
    ActivitySnapshot,
    Custom,
    RunStartedMeta,
    RunErrorMeta,
    RunErrorInfo,
    RunOutcome,
    MessageRole,
    RunInfo,
    TextSource,
    IntentSource,
    CardSource,
    ServerSource,
    CardContent,
    OpenCard,
    AnsweredCard,
    ExpiredCard,
    CardAction,
    CardActionRole,
    TurnQueuedValue,
    TurnDequeuedValue,
    TurnSentNowValue,
    ConversationArchivedValue,
    EmptyBody,
    CreateConversation,
    Conversation,
    ConversationList,
    SubmitTurn,
    SubmitIntent,
    AnswerCard,
    TurnAccepted,
    CancelResult,
    SendNowResult,
    TurnStatus,
    EventsPage,
    TailPage,
    Capability,
    CapabilityList,
    Health,
    Limits,
    ServerInfo,
    ErrorBody,
)

_REF_PREFIX: Final = "#/$defs/"

# Pydantic's `{}` would become `unknown` in TypeScript.
_JSON_VALUE_SCHEMA: Final[JsonSchemaValue] = {
    "title": "JsonValue",
    "description": (
        "Any JSON value. Numbers are finite; whole numbers lie between"
        " -(2^53 - 1) and 2^53 - 1."
    ),
    "anyOf": [
        {"type": "string"},
        # `1e400` is valid JSON that parses as infinity (see `WireJson`).
        {
            "type": "number",
            "minimum": -sys.float_info.max,
            "maximum": sys.float_info.max,
            "not": {
                "type": "integer",
                "not": {"minimum": -MAX_SAFE_INTEGER, "maximum": MAX_SAFE_INTEGER},
            },
        },
        {"type": "boolean"},
        {"type": "null"},
        {"type": "array", "items": {"$ref": f"{_REF_PREFIX}JsonValue"}},
        {"type": "object", "additionalProperties": {"$ref": f"{_REF_PREFIX}JsonValue"}},
    ],
}

DEFAULT_OUTPUT: Final = (
    Path(__file__).resolve().parents[4] / "contract" / "schema" / "contract.schema.json"
)
"""Where the schema lives in a repository checkout."""


class ContractJsonSchema(GenerateJsonSchema):
    """Describes the wire as producers write it: optional fields are not nullable."""

    def field_title_should_be_set(self, schema: object) -> bool:
        """Leave out field titles; they only repeat the field name."""
        return False

    def field_is_required(
        self,
        field: core_schema.ModelField
        | core_schema.DataclassField
        | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        """Mark discriminators required although they have a default."""
        inner = _core(field["schema"])
        if inner["type"] == "default" and _core(inner["schema"])["type"] == "literal":
            return True
        return super().field_is_required(field, total)

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        """Describe optional fields as their plain type, and drop literal defaults."""
        inner = _core(schema["schema"])
        nullable = inner
        # `Opt` wraps the nullable schema in a validator.
        while nullable["type"] == "function-before":
            nullable = _core(nullable["schema"])
        if schema.get("default", ...) is None and nullable["type"] == "nullable":
            # An empty optional field is left out, never null.
            return self.generate_inner(nullable["schema"])
        json_schema = super().default_schema(schema)
        if inner["type"] == "literal":
            json_schema.pop("default", None)
        return json_schema

    def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
        """Describe a model by the summary of its docstring."""
        json_schema = super().model_schema(schema)
        description = json_schema.get("description")
        if isinstance(description, str):
            # The Attributes section names Python fields, not wire keys.
            json_schema["description"] = description.split("\n\nAttributes:")[0]
        return json_schema

    def tagged_union_schema(
        self, schema: core_schema.TaggedUnionSchema
    ) -> JsonSchemaValue:
        """Emit a discriminator that strict JSON Schema validators accept."""
        json_schema = super().tagged_union_schema(schema)
        if "discriminator" in json_schema:
            # Ajv refuses `mapping` and wants the union marked as an object.
            json_schema["discriminator"].pop("mapping", None)
            json_schema = {"type": "object", **json_schema}
        return json_schema


def _core(schema: object) -> dict[str, Any]:
    # Every shape inspected here has the `type` and `schema` keys.
    return cast("dict[str, Any]", schema)


def _adapter(root: Any) -> TypeAdapter[Any]:
    return TypeAdapter(root)


def _root_name(root: Any) -> str:
    name = getattr(root, "__name__", None)
    if not isinstance(name, str):
        raise TypeError(f"contract root has no name: {root!r}")
    return name


def build_schema() -> dict[str, Any]:
    """Build the contract's JSON Schema bundle.

    Raises:
        RuntimeError: If a definition differs between validation and
            serialization or cannot be published.
    """
    inputs: list[tuple[str, Any, TypeAdapter[Any]]] = [
        (_root_name(root), "serialization", _adapter(root)) for root in _ROOTS
    ]
    key_map, top = TypeAdapter.json_schemas(
        inputs,
        ref_template=f"{_REF_PREFIX}{{model}}",
        schema_generator=ContractJsonSchema,
    )
    defs: dict[str, Any] = dict(top.get("$defs", {}))
    for (name, _), json_schema in key_map.items():
        ref = json_schema.get("$ref")
        if ref is None:
            defs[name] = {"title": name, **json_schema}
        elif ref != f"{_REF_PREFIX}{name}":
            raise RuntimeError(f"{name} is published as {ref}")
    defs["JsonValue"] = _JSON_VALUE_SCHEMA
    split = sorted(name for name in defs if name.endswith(("-Input", "-Output")))
    if split:
        raise RuntimeError(f"definitions differ between modes: {split}")
    return {
        "$schema": ContractJsonSchema.schema_dialect,
        "$id": f"urn:tack-kit:contract:{CONTRACT_VERSION}",
        "title": "TackKitContract",
        "description": (
            "A container for the contract's definitions; it describes no wire "
            "value itself. Validate a record or body against the definition of "
            f"its type, for example {_REF_PREFIX}EventRecord resolved against $id."
        ),
        "type": "object",
        "additionalProperties": False,
        "$defs": dict(sorted(defs.items())),
    }


def render_schema() -> str:
    """Render the contract's JSON Schema exactly as it is committed."""
    return json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Write the schema file, or with `--check` return 1 when it is stale."""
    parser = argparse.ArgumentParser(
        prog="python -m tack_kit.contract.export",
        description="Generate the tack-kit contract JSON Schema.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="schema file to write or check (default: %(default)s)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit with status 1 if the file differs from the models",
    )
    args = parser.parse_args(argv)
    output: Path = args.output
    rendered = render_schema()
    if args.check:
        try:
            current = output.read_text(encoding="utf-8")
        except FileNotFoundError:
            current = None
        if current != rendered:
            print(
                f"{output} is out of date; run python -m tack_kit.contract.export",
                file=sys.stderr,
            )
            return 1
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
