"""What an application writes to answer a turn, and what it is given.

The library mints every id and timestamp, so a handler can write only what
the contract allows (CONTRACT.md §5).
"""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal, Protocol

from tack_kit.contract.wire import JsonObject


class TurnError(Exception):
    """Ends the turn with the application's own error (CONTRACT.md §9.3).

    Any other exception ends it with `turn_failed`. When a `TurnError` is
    raised from another exception (`raise ... from error`), the server logs
    both as a warning.

    Args:
        code: A machine-readable code that is not one of the library's.
        message: A message that is safe to show users.
        retryable: Whether a new turn with the same input may succeed.
    """

    def __init__(
        self, code: str, message: str, *, retryable: bool | None = None
    ) -> None:
        super().__init__(code, message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class HistoryItem:
    """One message of the conversation, as a handler is given it.

    Attributes:
        turn_id: The run it was written in.
        interrupted: True for an answer whose run was cancelled or failed before
            it ended.
    """

    role: Literal["user", "assistant"]
    text: str
    turn_id: str
    interrupted: bool = False


@dataclass(frozen=True)
class JoinedTurn:
    """A turn sent now that joined another turn's run (CONTRACT.md §7.5).

    Attributes:
        page_context: Supplied by the client; not to be trusted.
    """

    turn_id: str
    text: str
    page_context: JsonObject | None


@dataclass(frozen=True)
class TurnInput:
    """The turn a handler answers.

    Attributes:
        turn_id: The turn, which is also the run's id.
        caller_id: Who sent it, as the server authenticated them.
        context: Supplied by the client; not to be trusted.
        page_context: Supplied by the client; not to be trusted.
        joined: The sent turns that joined this run (CONTRACT.md §7.5); their
            messages are also in `history`.
        history: The latest messages up to and including this turn's, oldest
            first.
    """

    conversation_id: str
    turn_id: str
    caller_id: str
    scope: str
    context: JsonObject | None
    text: str | None
    page_context: JsonObject | None
    joined: tuple[JoinedTurn, ...]
    history: tuple[HistoryItem, ...]


class MessageWriter(Protocol):
    """Writes the text of one assistant message."""

    @property
    def message_id(self) -> str:
        """The message's id, as the log carries it."""
        ...

    async def write(self, text: str) -> None:
        """Add text to the message.

        It may be held for up to `delta_merge_ms`, to be merged with later text.
        """
        ...


class RunEmitter(Protocol):
    """What a handler writes its answer with."""

    def message(self) -> AbstractAsyncContextManager[MessageWriter]:
        """Open an assistant message for `async with`; it ends on exit.

        A message opened while another is open fails the turn.
        """
        ...

    def tool(self, label: str | None) -> AbstractAsyncContextManager[None]:
        """Show a labelled tool call for `async with`; it ends on exit.

        A `label` of None writes nothing, for a step the user need not see.
        """
        ...

    async def wait_send_now(self) -> None:
        """Wait until the user sends queued turns now (CONTRACT.md §7.5).

        From its first call, the handler steers: a send now asks it to take
        the queued text turns with `steer` instead of ending its run. Until
        then, a send now stops it and the sent turns start a new run.
        """
        ...

    async def steer(self) -> tuple[JoinedTurn, ...]:
        """Take the queued text turns at the head of the queue into this run.

        Their messages are written to the log at once (§5.2), so no message of
        this run may be open. Returns the turns taken, oldest first; none when
        the queue is empty or its head is not a text turn.

        Raises:
            RuntimeError: A message of this run is open.
        """
        ...


TurnHandler = Callable[[TurnInput, RunEmitter], Awaitable[None]]
"""The application's code for one turn: `async def handler(turn, out)`.

Returning ends the turn as a success, and raising `TurnError` ends it with
the application's own error. Any end of the run (a stop, an archive, a timeout, a lost
lease) or a shutdown cancels the call; nothing it writes after that is kept.
"""
