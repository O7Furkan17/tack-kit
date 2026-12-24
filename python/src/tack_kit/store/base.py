"""What every store keeps and does, whatever holds the data.

A store locks a conversation, loads the rows of `view_keys`, calls the kernel's
pure step and commits the plan whole. Every rule lives in the kernel.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from tack_kit.clock import Clock
from tack_kit.contract import CardSource
from tack_kit.contract.wire import JsonObject
from tack_kit.log.kernel import (
    Accept,
    Cancel,
    Command,
    Emit,
    Fail,
    Finish,
    Plan,
    Renew,
    SendNow,
    Steer,
    StoredRecord,
    View,
)
from tack_kit.log.state import CardRow, ConversationState, TurnRow


class ConversationNotFoundError(LookupError):
    """The conversation does not exist, or no longer does."""


CREATE_WINDOW_MS: Final = 60_000
"""The window of `conversationsCreatePerMinute` (CONTRACT.md §2.7)."""


class CreateLimitedError(Exception):
    """The caller created its limit of conversations in the last minute.

    Attributes:
        retry_after_ms: How long until a create would succeed.
    """

    def __init__(self, retry_after_ms: int) -> None:
        """Create the error with the wait until a create would succeed."""
        super().__init__(f"retry after {retry_after_ms} ms")
        self.retry_after_ms = retry_after_ms


@dataclass(frozen=True)
class ConversationRow:
    """One conversation as its store holds it.

    Attributes:
        caller_id: The owner, the only one who sees it (§2.9 rule 3).
        last_active_at: When its latest user turn was accepted, else
            `created_at` (§2.4).
        open_run_seq: The `seq` of the open run's `RUN_STARTED`, if any.
    """

    id: str
    caller_id: str
    scope: str
    context: JsonObject | None
    title: str | None
    created_at: int
    last_active_at: int
    state: ConversationState
    open_run_seq: int | None = None


@dataclass(frozen=True)
class Need:
    """The rows a command names, loaded under the same lock as its state.

    Attributes:
        client_turn_id: Finds a turn the same request already created (§7.4).
        count_active_for: The caller whose active turns to count across every
            conversation (§2.7); None when no count is needed.
    """

    turn_ids: tuple[str, ...] = ()
    card_ids: tuple[str, ...] = ()
    client_turn_id: str | None = None
    count_active_for: str | None = None

    @staticmethod
    def of(cmd: Command) -> "Need":
        """The rows a kernel command needs beyond its conversation's state."""
        match cmd:
            case Accept(caller_id=caller, info=info):
                cards = (info.card_id,) if isinstance(info, CardSource) else ()
                return Need(
                    card_ids=cards,
                    client_turn_id=info.client_turn_id,
                    count_active_for=caller,
                )
            case Emit() | Steer() | Finish() | Fail() | Renew() | Cancel() | SendNow():
                return Need(turn_ids=(cmd.turn_id,))
            case _:
                return Need()


def view_keys(state: ConversationState, need: Need) -> tuple[list[str], list[str]]:
    """The ids of the turns and cards a view holds, without repeats.

    The open run's turn, the turns steered into it, every waiting turn, every open
    card, and what the command names. A named id may not exist.
    """
    turns: list[str] = []
    if state.run is not None:
        turns += [state.run.turn_id, *state.run.steered]
    turns += [entry.turn_id for entry in state.queue]
    turns += need.turn_ids
    cards = [*state.open_cards.values(), *need.card_ids]
    return list(dict.fromkeys(turns)), list(dict.fromkeys(cards))


def is_active(row: TurnRow) -> bool:
    """Whether a turn counts toward its caller's active turns (§2.7)."""
    return row.info.source != "server" and row.status in ("queued", "running")


def open_run_seq(before: ConversationRow, plan: Plan) -> int | None:
    """The `seq` of the open run's `RUN_STARTED` after a plan is committed."""
    run = plan.state.run
    if run is None:
        return None
    previous = before.state.run
    if previous is not None and previous.turn_id == run.turn_id:
        return before.open_run_seq
    for record in plan.append:
        event = json.loads(record.data)
        if event["type"] == "RUN_STARTED" and event["runId"] == run.turn_id:
            return record.seq
    msg = f"run {run.turn_id} is open but its RUN_STARTED is not in the append"
    raise AssertionError(msg)


def is_due(state: ConversationState, now_ms: int) -> bool:
    """Whether recovery is due for a conversation (§5.3 rule 11)."""
    run = state.run
    return run is not None and (
        now_ms >= run.lease_expires_ms or now_ms > run.deadline_ms
    )


@dataclass(frozen=True)
class LogPage:
    """Records read in one snapshot of a conversation.

    Attributes:
        has_more: Whether records follow the last one returned.
    """

    records: tuple[StoredRecord, ...]
    has_more: bool
    last_seq: int
    archived: bool


@dataclass(frozen=True)
class TailPage:
    """The last runs of a log, read in one snapshot (CONTRACT.md §7.6).

    Attributes:
        start: The `from` of the page: a clean start, or 1.
        has_more: Whether records below `before` follow the last one returned.
    """

    start: int
    records: tuple[StoredRecord, ...]
    has_more: bool
    last_seq: int
    archived: bool


Step = Callable[[View, int], Plan]
"""Decides one command on a view and the clock reading in ms (`kernel.step`)."""


class Store(Protocol):
    """Holds conversations, their logs and their rows.

    Another caller's conversation is not found, like an unknown id.
    """

    @property
    def clock(self) -> Clock:
        """The clock every timestamp of this store comes from (§2.4)."""
        ...

    async def create_conversation(
        self,
        caller_id: str,
        scope: str,
        context: JsonObject | None,
        *,
        per_minute: int | None = None,
    ) -> ConversationRow:
        """Create a conversation with an empty log.

        Raises:
            CreateLimitedError: The caller created `per_minute` conversations in
                the last `CREATE_WINDOW_MS`, across scopes (§2.7).
        """
        ...

    async def get_or_create_current(
        self,
        caller_id: str,
        scope: str,
        context: JsonObject | None,
        *,
        per_minute: int | None = None,
    ) -> tuple[ConversationRow, bool]:
        """Return the caller's current conversation in a scope, or create one.

        Concurrent calls share one conversation (§7.2). The flag tells whether this
        call created it; `context` is used only then.

        Raises:
            CreateLimitedError: As `create_conversation`, only when it would create.
        """
        ...

    async def find_current(self, caller_id: str, scope: str) -> ConversationRow | None:
        """The caller's current conversation in a scope (§7.2).

        The live one with the greatest `last_active_at`, then the greatest id.
        """
        ...

    async def list_conversations(
        self,
        caller_id: str,
        *,
        scope: str | None,
        archived: bool,
        after: tuple[int, str] | None,
        limit: int,
    ) -> Sequence[ConversationRow]:
        """List the caller's conversations by `last_active_at`, then id, descending.

        A `scope` of None lists every scope. The list continues after the
        `(last_active_at, id)` in `after`.

        Raises:
            ValueError: `limit` is negative.
        """
        ...

    async def get_conversation(
        self, conversation_id: str, caller_id: str
    ) -> ConversationRow | None:
        """A conversation of the caller, or None."""
        ...

    async def set_title(self, conversation_id: str, title: str) -> None:
        """Set a conversation's title, if it exists. It writes no record."""
        ...

    async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
        """Decide one command under the conversation's lock and commit it whole.

        Reads the clock once. Every append to a log goes through here.

        Raises:
            ConversationNotFoundError: If the conversation does not exist.
        """
        ...

    async def read_log(
        self, conversation_id: str, after: int, limit: int, before: int | None = None
    ) -> LogPage | None:
        """Read records with a greater `seq` than `after`, in one snapshot.

        Args:
            conversation_id: The conversation.
            after: Only records with a greater `seq`.
            limit: At most this many records.
            before: Only records with a smaller `seq`; None for no bound.

        Returns:
            The page, or None when the conversation does not exist.

        Raises:
            ValueError: `limit` is negative.
        """
        ...

    async def read_tail(
        self, conversation_id: str, turns: int, before: int | None, limit: int
    ) -> TailPage | None:
        """Read from the clean start at or before the `turns`-th last run start.

        Args:
            conversation_id: The conversation.
            turns: How many run starts below `before` to reach back.
            before: Only records with a smaller `seq`; None reads to the end.
            limit: At most this many records.

        Returns:
            The page (CONTRACT.md §7.6), or None when the conversation does
            not exist.

        Raises:
            ValueError: `limit` is negative or `turns` is below 1.
        """
        ...

    async def get_turn(self, conversation_id: str, turn_id: str) -> TurnRow | None:
        """A turn of a conversation."""
        ...

    async def get_card(self, conversation_id: str, card_id: str) -> CardRow | None:
        """A card of a conversation."""
        ...

    async def due_runs(self, now_ms: int, limit: int) -> Sequence[str]:
        """Conversations whose open run is due for recovery (§5.3 rule 11)."""
        ...

    async def purge_conversation(self, conversation_id: str) -> None:
        """Delete a conversation with its log, turns and cards, if it exists.

        Wakes its followers, who then find it gone.
        """
        ...
