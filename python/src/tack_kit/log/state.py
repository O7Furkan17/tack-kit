"""What the server keeps about one conversation besides its log."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import TypeAdapter

from tack_kit.contract import OpenCard, RunInfo, TurnStatus
from tack_kit.contract.wire import JsonObject

Source = Literal["text", "intent", "card", "server"]
"""What started a turn (CONTRACT.md §4.1)."""


@dataclass(frozen=True)
class OpenRun:
    """The run that is open.

    Attributes:
        deadline_ms: `started_ms` plus the run's `maxSeconds`.
        lease_expires_ms: 0 in a state rebuilt from the log, which has no leases.
        steered: The turns taken into the run, which take its status (§5.3).
    """

    turn_id: str
    source: Source
    started_ms: int
    deadline_ms: int
    lease_expires_ms: int = 0
    steered: tuple[str, ...] = ()


@dataclass(frozen=True)
class QueueEntry:
    """A turn waiting behind the open run.

    Attributes:
        sent: Whether a send now covers it (§7.5).
    """

    turn_id: str
    source: Source
    sent: bool = False


@dataclass(frozen=True)
class ConversationState:
    """The state of one conversation between two appends.

    Attributes:
        last_ts: The conversation's `createdAt` while the log is empty (§2.4).
        tools: The open tool calls, in the order they started.
        open_cards: The id of the open card, by kind.
        queue: The waiting turns, oldest first.
        paused: Whether the queue waits for a user's request (§5.1 rule 6).
    """

    last_ts: int
    last_seq: int = 0
    archived: bool = False
    run: OpenRun | None = None
    message: str | None = None
    tools: tuple[str, ...] = ()
    open_cards: Mapping[str, str] = field(default_factory=dict[str, str])
    queue: tuple[QueueEntry, ...] = ()
    paused: bool = False


@dataclass(frozen=True)
class TurnRow:
    """One accepted turn.

    Attributes:
        caller_id: None for a server run.
        meaning_hash: The hash of its meaning fields (§7.4); None for a server
            run.
        page_context: Kept until the turn ends or is dequeued (§7.4).
        key: A server run's merge key (§5.1 rule 8); None never merges.
    """

    turn_id: str
    info: RunInfo
    status: TurnStatus
    caller_id: str | None = None
    meaning_hash: str | None = None
    text: str | None = None
    args: JsonObject | None = None
    page_context: JsonObject | None = None
    job: str | None = None
    key: str | None = None


@dataclass(frozen=True)
class CardRow:
    """One card.

    Attributes:
        opened: The content of its first snapshot, which later ones repeat.
    """

    card_id: str
    kind: str
    state: Literal["open", "answered", "expired"]
    opened: OpenCard


_STATE: Final = TypeAdapter(ConversationState)


def dump_state(state: ConversationState) -> bytes:
    """Serialize a conversation's state for its store."""
    return _STATE.dump_json(state)


def load_state(raw: bytes) -> ConversationState:
    """Read a conversation's state back from its store.

    Raises:
        pydantic.ValidationError: If the bytes are not a stored state.
    """
    return _STATE.validate_json(raw)
