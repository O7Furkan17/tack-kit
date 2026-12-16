"""What every store keeps and does, whatever holds the data.

A store makes no decision about a conversation. It locks one conversation,
loads the rows the kernel needs by the fixed rule of `view_keys`, calls the
kernel's pure step and commits the plan whole (CONTRACT.md §2.4, §5). Every
rule lives in the kernel, so a backend has no rule to get wrong.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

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


@dataclass(frozen=True)
class ConversationRow:
    """One conversation as its store holds it.

    Attributes:
        id: The conversation's id.
        caller_id: Who owns it. Only the owner sees it (§2.9 rule 3).
        scope: Its scope.
        context: The context it was created with.
        title: Its title, once the server or the app set one.
        created_at: When it was created (§2.4).
        last_active_at: When its most recent user turn was accepted, or
            `created_at` while none was (§2.4).
        state: Its state after its last append.
        open_run_seq: The `seq` of the open run's `RUN_STARTED`, if a run is
            open.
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
        turn_ids: The turns the command names.
        card_ids: The cards the command names.
        client_turn_id: The `clientTurnId` of an acceptance, to find a turn
            the same request already created (§7.4).
        count_active_for: The caller whose running and queued user turns,
            across every conversation, the kernel counts for the per-caller
            limit (§2.7). None when no count is needed.
    """

    turn_ids: tuple[str, ...] = ()
    card_ids: tuple[str, ...] = ()
    client_turn_id: str | None = None
    count_active_for: str | None = None

    @staticmethod
    def of(cmd: Command) -> "Need":
        """The rows a kernel command needs beyond its conversation's state.

        Args:
            cmd: The command.

        Returns:
            What to load for it.
        """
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
    """The turns and cards a view holds, by the rule every store follows.

    The open run's turn, the turns steered into it, every waiting turn and
    the turns the command names; every open card and the cards it names.
    Every backend loads the same rows, so the kernel decides the same way on
    each.

    Args:
        state: The conversation's state.
        need: What the command names.

    Returns:
        The turn ids and the card ids to load, without repeats. A named id
        that does not exist is simply not found.
    """
    turns: list[str] = []
    if state.run is not None:
        turns += [state.run.turn_id, *state.run.steered]
    turns += [entry.turn_id for entry in state.queue]
    turns += need.turn_ids
    cards = [*state.open_cards.values(), *need.card_ids]
    return list(dict.fromkeys(turns)), list(dict.fromkeys(cards))


def is_active(row: TurnRow) -> bool:
    """Whether a turn counts toward its caller's active turns (§2.7).

    Args:
        row: The turn.

    Returns:
        True for a running or queued text, intent or card turn.
    """
    return row.info.source != "server" and row.status in ("queued", "running")


def open_run_seq(before: ConversationRow, plan: Plan) -> int | None:
    """The `seq` of the open run's `RUN_STARTED` after a plan is committed.

    Args:
        before: The conversation before the plan.
        plan: The plan.

    Returns:
        The seq, or None when no run is open.
    """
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
    """Whether recovery is due for a conversation (§5.3 rule 11).

    Args:
        state: The conversation's state.
        now_ms: The clock reading.

    Returns:
        True when its open run's lease has expired or its deadline has
        passed.
    """
    run = state.run
    return run is not None and (
        now_ms >= run.lease_expires_ms or now_ms > run.deadline_ms
    )


@dataclass(frozen=True)
class LogPage:
    """Records read in one snapshot of a conversation.

    Attributes:
        records: The records after the cursor, at most the limit.
        has_more: Whether records follow the last one returned.
        last_seq: The conversation's `lastSeq` in the same snapshot.
        archived: Whether it was archived in the same snapshot.
    """

    records: tuple[StoredRecord, ...]
    has_more: bool
    last_seq: int
    archived: bool


Step = Callable[[View, int], Plan]
"""Decides one command on a view and the clock reading in ms (`kernel.step`)."""


class Store(Protocol):
    """Holds conversations, their logs and their rows.

    A conversation is visible only to its owner: a lookup by another caller
    finds nothing, as one by an unknown id does.
    """

    @property
    def clock(self) -> Clock:
        """The clock every timestamp of this store comes from (§2.4)."""
        ...

    async def create_conversation(
        self, caller_id: str, scope: str, context: JsonObject | None
    ) -> ConversationRow:
        """Create a conversation with an empty log.

        Args:
            caller_id: Its owner.
            scope: Its scope.
            context: Its context.

        Returns:
            The new conversation; `created_at` and `last_active_at` are the
            clock's reading.
        """
        ...

    async def get_or_create_current(
        self, caller_id: str, scope: str, context: JsonObject | None
    ) -> tuple[ConversationRow, bool]:
        """Return the caller's current conversation in a scope, or create one.

        Concurrent calls for one caller and scope share one conversation
        (§7.2).

        Args:
            caller_id: The caller.
            scope: The scope.
            context: The context, used only when a conversation is created.

        Returns:
            The conversation and whether this call created it.
        """
        ...

    async def find_current(self, caller_id: str, scope: str) -> ConversationRow | None:
        """The caller's current conversation in a scope (§7.2).

        Args:
            caller_id: The caller.
            scope: The scope.

        Returns:
            The caller's non-archived conversation in the scope with the
            greatest `last_active_at`, ties broken by the greatest id, or
            None.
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
        """List the caller's conversations, most recently active first.

        Args:
            caller_id: The caller.
            scope: Only this scope, or every scope when None.
            archived: List archived conversations instead of live ones.
            after: The `(last_active_at, id)` of the last conversation of the
                page before; the list continues after it.
            limit: The most conversations to return.

        Returns:
            Conversations ordered by `last_active_at`, then id, descending.

        Raises:
            ValueError: `limit` is negative.
        """
        ...

    async def get_conversation(
        self, conversation_id: str, caller_id: str
    ) -> ConversationRow | None:
        """A conversation of the caller.

        Args:
            conversation_id: The conversation.
            caller_id: The caller.

        Returns:
            The conversation, or None when it does not exist or is not the
            caller's.
        """
        ...

    async def set_title(self, conversation_id: str, title: str) -> None:
        """Set a conversation's title. It writes no record.

        Does nothing when the conversation does not exist.

        Args:
            conversation_id: The conversation.
            title: The title.
        """
        ...

    async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
        """Decide one command under the conversation's lock and commit it.

        The store loads the view by `view_keys`, reads the clock once, calls
        `step`, and commits the plan whole or not at all. Every append to a
        log goes through here.

        Args:
            conversation_id: The conversation.
            need: The rows the command names.
            step: The decision.

        Returns:
            The committed plan.

        Raises:
            ConversationNotFoundError: If the conversation does not exist.
        """
        ...

    async def read_log(
        self, conversation_id: str, after: int, limit: int
    ) -> LogPage | None:
        """Read records after a cursor, in one snapshot.

        Args:
            conversation_id: The conversation.
            after: Return records with a greater `seq`.
            limit: The most records to return.

        Returns:
            The page, or None when the conversation does not exist.

        Raises:
            ValueError: `limit` is negative.
        """
        ...

    async def get_turn(self, conversation_id: str, turn_id: str) -> TurnRow | None:
        """A turn of a conversation.

        Args:
            conversation_id: The conversation.
            turn_id: The turn.

        Returns:
            The turn, or None.
        """
        ...

    async def get_card(self, conversation_id: str, card_id: str) -> CardRow | None:
        """A card of a conversation.

        Args:
            conversation_id: The conversation.
            card_id: The card.

        Returns:
            The card, or None.
        """
        ...

    async def due_runs(self, now_ms: int, limit: int) -> Sequence[str]:
        """Conversations whose open run is due for recovery (§5.3 rule 11).

        Args:
            now_ms: The clock reading.
            limit: The most conversations to return.

        Returns:
            Their ids.
        """
        ...

    async def purge_conversation(self, conversation_id: str) -> None:
        """Delete a conversation with its log, turns and cards.

        Wakes the conversation's followers, who then find it gone. Does
        nothing when the conversation does not exist.

        Args:
            conversation_id: The conversation.
        """
        ...
