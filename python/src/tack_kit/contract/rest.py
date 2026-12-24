"""Request and response bodies of the HTTP routes."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator
from typing_extensions import TypeAliasType

from tack_kit.contract.events import EventRecord
from tack_kit.contract.wire import (
    MAX_SAFE_INTEGER,
    ActionId,
    ClientTurnId,
    Code,
    Id,
    JsonObject,
    Ms,
    Name,
    Opt,
    Scope,
    TurnSeconds,
    TurnText,
    Version,
    WholeNumber,
    WireModel,
)

Seq = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER), WholeNumber]
"""A log position; 0 means the log is empty."""

RecordSeq = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER), WholeNumber]
"""The `seq` of a record, which starts at 1."""

Limit = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER), WholeNumber]
"""A positive limit value published by the server."""

TurnStatus = TypeAliasType(
    "TurnStatus",
    Annotated[
        Literal["queued", "running", "succeeded", "cancelled", "failed"],
        Field(description="A turn's status, derived from the event log."),
    ],
)
"""A turn's status, derived from the event log."""


class EmptyBody(WireModel):
    """The body of routes that take no input: exactly `{}`."""


class CreateConversation(WireModel):
    """Request body to create, or get or create, a conversation."""

    scope: Scope
    context: Opt[JsonObject] = None


class Conversation(WireModel):
    """A conversation."""

    id: Id
    scope: Scope
    title: Opt[Annotated[str, Field(min_length=1, max_length=200)]] = None
    context: Opt[JsonObject] = None
    archived: bool
    last_seq: Seq
    open_run_seq: Opt[RecordSeq] = None
    created_at: Ms
    last_active_at: Ms

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        # The schema cannot compare two fields (CONTRACT.md §7.1).
        if self.open_run_seq is not None and self.open_run_seq > self.last_seq:
            raise ValueError("openRunSeq is after lastSeq")
        if self.last_active_at < self.created_at:
            raise ValueError("lastActiveAt is before createdAt")
        return self


class ConversationList(WireModel):
    """One page of conversations, most recently active first."""

    conversations: list[Conversation]
    next_cursor: Opt[Annotated[str, Field(min_length=1, max_length=512)]] = None


class SubmitTurn(WireModel):
    """Request body of a typed turn."""

    client_turn_id: ClientTurnId
    text: TurnText
    max_seconds: Opt[TurnSeconds] = None
    page_context: Opt[JsonObject] = None


class SubmitIntent(WireModel):
    """Request body of an intent turn."""

    client_turn_id: ClientTurnId
    intent: Name
    args: Opt[JsonObject] = None
    max_seconds: Opt[TurnSeconds] = None
    page_context: Opt[JsonObject] = None


class AnswerCard(WireModel):
    """Request body of a card answer."""

    client_turn_id: ClientTurnId
    action: ActionId
    args: Opt[JsonObject] = None
    max_seconds: Opt[TurnSeconds] = None
    page_context: Opt[JsonObject] = None


class TurnAccepted(WireModel):
    """Response of the three turn routes."""

    turn_id: Id
    status: TurnStatus
    created: bool


class CancelResult(WireModel):
    """Response of the cancel route."""

    turn_id: Id
    status: TurnStatus


class SendNowResult(WireModel):
    """Response of the send-now route (CONTRACT.md §7.5)."""

    turn_id: Id
    status: TurnStatus


class EventsPage(WireModel):
    """One page of the event log."""

    events: list[EventRecord]
    has_more: bool
    last_seq: Seq
    archived: bool


class TailPage(WireModel):
    """The last turns of the event log, from a clean start (CONTRACT.md §7.6).

    Attributes:
        start: The `seq` the page starts at, `from` on the wire.
    """

    start: RecordSeq = Field(alias="from")
    events: list[EventRecord]
    has_more: bool
    last_seq: Seq
    archived: bool


class Capability(WireModel):
    """An entry the UI offers, for example in a menu, that starts an intent."""

    id: Name
    label: Annotated[str, Field(min_length=1, max_length=80)]
    intent: Name
    args: Opt[JsonObject] = None
    description: Opt[Annotated[str, Field(min_length=1, max_length=200)]] = None
    icon: Opt[Annotated[str, Field(min_length=1, max_length=64)]] = None


class CapabilityList(WireModel):
    """Response of the capabilities route, already filtered for the caller."""

    capabilities: list[Capability]


class Limits(WireModel):
    """The limits the server enforces, as published by `GET /health`."""

    body_max_bytes: Limit
    text_max_chars: Limit
    json_max_bytes: Limit
    json_max_depth: Limit
    queued_turns_max: Limit
    active_turns_max_per_caller: Opt[Limit] = None
    conversations_create_per_minute: Opt[Limit] = None
    streams_max_per_caller: Opt[Limit] = None
    events_page_max: Limit
    conversations_page_max: Limit
    turn_max_seconds: TurnSeconds
    turn_default_seconds: TurnSeconds
    turn_request_max_seconds: Opt[TurnSeconds] = None
    stream_max_seconds: Limit


class ServerInfo(WireModel):
    """The server implementation, sent only when the host opts in."""

    name: Annotated[str, Field(min_length=1)]
    version: Annotated[str, Field(min_length=1)]


class Health(WireModel):
    """Response of `GET /health`."""

    status: Literal["ok"]
    contract: Version
    contracts: Opt[Annotated[list[Version], Field(min_length=1)]] = None
    server: Opt[ServerInfo] = None
    limits: Limits


class ErrorBody(WireModel):
    """The body of every non-2xx response."""

    code: Code
    message: Annotated[str, Field(min_length=1)]
    retryable: Opt[bool] = None
