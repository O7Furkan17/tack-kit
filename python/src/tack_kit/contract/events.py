"""The AG-UI events tack-kit emits, and the record that carries them."""

# Pyright rejects narrowing a mutable field, but wire models are frozen.
# pyright: reportIncompatibleVariableOverride=false

import json
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator
from typing_extensions import TypeAliasType

from tack_kit.contract.cards import CardContent
from tack_kit.contract.custom import LIBRARY_CUSTOM_VALUES, RESERVED_CUSTOM_PREFIX
from tack_kit.contract.runs import RunInfo
from tack_kit.contract.wire import (
    MAX_SAFE_INTEGER,
    CardKind,
    Code,
    Id,
    Ms,
    Opt,
    WholeNumber,
    WireJson,
    WireModel,
)


class BaseEvent(WireModel):
    """Fields every event carries."""

    # First, so that `type` is the first JSON key.
    type: str
    timestamp: Ms


class RunStartedMeta(WireModel):
    """The `metadata` of `RUN_STARTED`."""

    tack_kit: RunInfo = Field(
        validation_alias="tack-kit", serialization_alias="tack-kit"
    )


class RunErrorInfo(WireModel):
    """The tack-kit part of a `RUN_ERROR`'s metadata."""

    retryable: bool


class RunErrorMeta(WireModel):
    """The `metadata` of `RUN_ERROR`."""

    tack_kit: RunErrorInfo = Field(
        validation_alias="tack-kit", serialization_alias="tack-kit"
    )


class RunOutcome(WireModel):
    """Why a run ended without failing."""

    type: Literal["success", "cancelled"]


class RunStarted(BaseEvent):
    """A turn starts. The first event of every turn."""

    type: Literal["RUN_STARTED"] = "RUN_STARTED"
    thread_id: Id
    run_id: Id
    metadata: RunStartedMeta


class RunFinished(BaseEvent):
    """A turn ends normally or after a cancel."""

    type: Literal["RUN_FINISHED"] = "RUN_FINISHED"
    thread_id: Id
    run_id: Id
    outcome: RunOutcome


class RunError(BaseEvent):
    """A turn fails. Closes the open run, which it does not name."""

    type: Literal["RUN_ERROR"] = "RUN_ERROR"
    code: Code
    message: Annotated[str, Field(min_length=1)]
    metadata: Opt[RunErrorMeta] = None


MessageRole = TypeAliasType(
    "MessageRole",
    Annotated[
        Literal["user", "assistant"],
        Field(description="Who a text message is from."),
    ],
)
"""Who a text message is from."""


class TextMessageStart(BaseEvent):
    """User text is recorded, or the assistant starts a reply."""

    type: Literal["TEXT_MESSAGE_START"] = "TEXT_MESSAGE_START"
    message_id: Id
    role: MessageRole


class TextMessageContent(BaseEvent):
    """Text to append to an open message."""

    type: Literal["TEXT_MESSAGE_CONTENT"] = "TEXT_MESSAGE_CONTENT"
    message_id: Id
    delta: Annotated[str, Field(min_length=1)]


class TextMessageEnd(BaseEvent):
    """A text message is closed."""

    type: Literal["TEXT_MESSAGE_END"] = "TEXT_MESSAGE_END"
    message_id: Id


class ToolCallStart(BaseEvent):
    """A tool with a status label starts."""

    type: Literal["TOOL_CALL_START"] = "TOOL_CALL_START"
    tool_call_id: Id
    tool_call_name: Annotated[str, Field(min_length=1, max_length=120)]
    parent_message_id: Opt[Id] = None


class ToolCallEnd(BaseEvent):
    """A tool call finished, successfully or not."""

    type: Literal["TOOL_CALL_END"] = "TOOL_CALL_END"
    tool_call_id: Id


class ToolCallResult(BaseEvent):
    """Closes a tool call for AG-UI consumers without revealing its result."""

    type: Literal["TOOL_CALL_RESULT"] = "TOOL_CALL_RESULT"
    message_id: Id
    tool_call_id: Id
    content: Literal[""]


class ActivitySnapshot(BaseEvent):
    """A card opens, is answered or expires. Every change is a full snapshot."""

    type: Literal["ACTIVITY_SNAPSHOT"] = "ACTIVITY_SNAPSHOT"
    message_id: Id
    activity_type: CardKind
    content: CardContent

    @model_validator(mode="after")
    def _check_kind(self) -> Self:
        # The schema's `not` keyword is not part of validation.
        if self.activity_type.startswith(RESERVED_CUSTOM_PREFIX):
            raise ValueError("the tack-kit. card kind prefix is reserved")
        return self


class Custom(BaseEvent):
    """An app event, or a `tack-kit.*` library notice."""

    type: Literal["CUSTOM"] = "CUSTOM"
    name: Annotated[
        str,
        Field(
            max_length=128,
            pattern=r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9_-]*)+$",
            # The schema's form of the validator below; validation ignores it.
            json_schema_extra={
                "not": {
                    "pattern": r"^tack-kit\.",
                    "not": {"enum": [*sorted(LIBRARY_CUSTOM_VALUES)]},
                }
            },
        ),
    ]
    value: WireJson

    @model_validator(mode="after")
    def _check_library_value(self) -> Self:
        if not self.name.startswith(RESERVED_CUSTOM_PREFIX):
            return self
        value_model = LIBRARY_CUSTOM_VALUES.get(self.name)
        if value_model is None:
            raise ValueError("unknown tack-kit CUSTOM name")
        try:
            # Validated as JSON, so the wire rules apply.
            value_model.model_validate_json(json.dumps(self.value))
        except ValidationError:
            raise ValueError(f"value does not match {self.name}") from None
        return self


ChatEvent = TypeAliasType(
    "ChatEvent",
    Annotated[
        RunStarted
        | RunFinished
        | RunError
        | TextMessageStart
        | TextMessageContent
        | TextMessageEnd
        | ToolCallStart
        | ToolCallEnd
        | ToolCallResult
        | ActivitySnapshot
        | Custom,
        Field(
            discriminator="type",
            description="Every event type tack-kit emits, tagged by `type`.",
        ),
    ],
)
"""Every event type tack-kit emits, tagged by `type`."""


class EventRecord(WireModel):
    """One entry of a conversation's event log."""

    seq: Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER), WholeNumber]
    event: ChatEvent
