"""A store that keeps everything in this process's memory.

For tests, examples and a single process that may lose its conversations on
restart. Nothing is written to disk.
"""

from collections.abc import Callable, Sequence
from dataclasses import replace

from tack_kit.clock import Clock, SystemClock
from tack_kit.contract.wire import JsonObject
from tack_kit.ids import Uuid7Ids
from tack_kit.log.kernel import Plan, StoredRecord, View
from tack_kit.log.state import CardRow, ConversationState, TurnRow
from tack_kit.store.base import (
    ConversationNotFoundError,
    ConversationRow,
    LogPage,
    Need,
    Step,
    is_active,
    is_due,
    open_run_seq,
    view_keys,
)
from tack_kit.store.notify import Notifier


class _Log:
    # Everything one conversation holds besides its row.
    def __init__(self) -> None:
        self.records: list[StoredRecord] = []
        self.turns: dict[str, TurnRow] = {}
        self.client_turns: dict[str, str] = {}
        self.cards: dict[str, CardRow] = {}


class MemoryStore:
    """Keeps conversations in memory.

    A transaction runs from loading its view to committing its plan without
    yielding to the event loop, so it is atomic and serialized with every
    other one by construction; no lock is needed.

    Args:
        clock: The clock of every timestamp. Defaults to the system clock.
        notifier: Woken after each commit that appends records.
        ids: Mints conversation ids. Defaults to UUIDv7 on `clock`.
    """

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        notifier: Notifier | None = None,
        ids: Callable[[], str] | None = None,
    ) -> None:
        self._clock = clock or SystemClock()
        self._notifier = notifier
        self._ids = ids or Uuid7Ids(self._clock)
        self._rows: dict[str, ConversationRow] = {}
        self._logs: dict[str, _Log] = {}
        # The caller's running and queued user turns, as (conversation, turn).
        self._active: dict[str, set[tuple[str, str]]] = {}

    @property
    def clock(self) -> Clock:
        """The clock every timestamp of this store comes from."""
        return self._clock

    async def create_conversation(
        self, caller_id: str, scope: str, context: JsonObject | None
    ) -> ConversationRow:
        """Create a conversation with an empty log.

        Args:
            caller_id: Its owner.
            scope: Its scope.
            context: Its context.

        Returns:
            The new conversation.
        """
        return self._create(caller_id, scope, context)

    def _create(
        self, caller_id: str, scope: str, context: JsonObject | None
    ) -> ConversationRow:
        now = self._clock.now_ms()
        row = ConversationRow(
            id=self._ids(),
            caller_id=caller_id,
            scope=scope,
            context=context,
            title=None,
            created_at=now,
            last_active_at=now,
            state=ConversationState(last_ts=now),
        )
        self._rows[row.id] = row
        self._logs[row.id] = _Log()
        return row

    async def get_or_create_current(
        self, caller_id: str, scope: str, context: JsonObject | None
    ) -> tuple[ConversationRow, bool]:
        """Return the caller's current conversation in a scope, or create one.

        Args:
            caller_id: The caller.
            scope: The scope.
            context: The context, used only when a conversation is created.

        Returns:
            The conversation and whether this call created it.
        """
        # No await between the lookup and the create: racing calls share one.
        current = self._current(caller_id, scope)
        if current is not None:
            return current, False
        return self._create(caller_id, scope, context), True

    async def find_current(self, caller_id: str, scope: str) -> ConversationRow | None:
        """The caller's current conversation in a scope.

        Args:
            caller_id: The caller.
            scope: The scope.

        Returns:
            The conversation, or None.
        """
        return self._current(caller_id, scope)

    def _current(self, caller_id: str, scope: str) -> ConversationRow | None:
        live = [
            row
            for row in self._rows.values()
            if row.caller_id == caller_id
            and row.scope == scope
            and not row.state.archived
        ]
        return max(live, key=_order, default=None)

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
            after: The `(last_active_at, id)` the list continues after.
            limit: The most conversations to return.

        Returns:
            The conversations, in order.

        Raises:
            ValueError: `limit` is negative.
        """
        _check_limit(limit)
        rows = sorted(
            (
                row
                for row in self._rows.values()
                if row.caller_id == caller_id
                and (scope is None or row.scope == scope)
                and row.state.archived == archived
                and (after is None or _order(row) < after)
            ),
            key=_order,
            reverse=True,
        )
        return rows[:limit]

    async def get_conversation(
        self, conversation_id: str, caller_id: str
    ) -> ConversationRow | None:
        """A conversation of the caller.

        Args:
            conversation_id: The conversation.
            caller_id: The caller.

        Returns:
            The conversation, or None.
        """
        row = self._rows.get(conversation_id)
        return row if row is not None and row.caller_id == caller_id else None

    async def set_title(self, conversation_id: str, title: str) -> None:
        """Set a conversation's title.

        Args:
            conversation_id: The conversation.
            title: The title.
        """
        row = self._rows.get(conversation_id)
        if row is not None:
            self._rows[conversation_id] = replace(row, title=title)

    async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
        """Decide one command and commit it.

        Args:
            conversation_id: The conversation.
            need: The rows the command names.
            step: The decision.

        Returns:
            The committed plan.

        Raises:
            ConversationNotFoundError: If the conversation does not exist.
        """
        row = self._rows.get(conversation_id)
        log = self._logs.get(conversation_id)
        if row is None or log is None:
            raise ConversationNotFoundError(conversation_id)
        turn_ids, card_ids = view_keys(row.state, need)
        replayed_id = (
            None
            if need.client_turn_id is None
            else log.client_turns.get(need.client_turn_id)
        )
        view = View(
            conversation_id=conversation_id,
            state=row.state,
            turns={t: log.turns[t] for t in turn_ids if t in log.turns},
            cards={c: log.cards[c] for c in card_ids if c in log.cards},
            replayed=None if replayed_id is None else log.turns[replayed_id],
            active_turns=(
                0
                if need.count_active_for is None
                else len(self._active.get(need.count_active_for, ()))
            ),
        )
        plan = step(view, self._clock.now_ms())
        self._commit(row, log, plan)
        if plan.append and self._notifier is not None:
            self._notifier.publish(conversation_id)
        return plan

    def _commit(self, row: ConversationRow, log: _Log, plan: Plan) -> None:
        # Everything that can refuse the plan runs before the first write, and
        # no await runs between the first write and the last, so the plan
        # lands whole or not at all.
        run_seq = open_run_seq(row, plan)
        log.records += plan.append
        for turn in plan.turns:
            log.turns[turn.turn_id] = turn
            if turn.info.source != "server":
                log.client_turns[turn.info.client_turn_id] = turn.turn_id
            self._track(row.id, turn)
        for turn_id in plan.forget:
            # Only held server runs are forgotten; they never count as active.
            log.turns.pop(turn_id, None)
        for card in plan.cards:
            log.cards[card.card_id] = card
        self._rows[row.id] = replace(
            row,
            state=plan.state,
            last_active_at=(
                row.last_active_at
                if plan.last_active_at is None
                else plan.last_active_at
            ),
            open_run_seq=run_seq,
        )

    def _track(self, conversation_id: str, turn: TurnRow) -> None:
        if turn.caller_id is None:
            return
        active = self._active.setdefault(turn.caller_id, set())
        key = (conversation_id, turn.turn_id)
        if is_active(turn):
            active.add(key)
        else:
            active.discard(key)

    async def read_log(
        self, conversation_id: str, after: int, limit: int
    ) -> LogPage | None:
        """Read records after a cursor.

        Args:
            conversation_id: The conversation.
            after: Return records with a greater `seq`.
            limit: The most records to return.

        Returns:
            The page, or None when the conversation does not exist.

        Raises:
            ValueError: `limit` is negative.
        """
        _check_limit(limit)
        row = self._rows.get(conversation_id)
        log = self._logs.get(conversation_id)
        if row is None or log is None:
            return None
        start = max(after, 0)
        # Seqs run from 1 without gaps, so the records after `after` start at
        # index `after`.
        records = tuple(log.records[start : start + limit])
        return LogPage(
            records=records,
            has_more=start + len(records) < len(log.records),
            last_seq=row.state.last_seq,
            archived=row.state.archived,
        )

    async def get_turn(self, conversation_id: str, turn_id: str) -> TurnRow | None:
        """A turn of a conversation.

        Args:
            conversation_id: The conversation.
            turn_id: The turn.

        Returns:
            The turn, or None.
        """
        log = self._logs.get(conversation_id)
        return None if log is None else log.turns.get(turn_id)

    async def get_card(self, conversation_id: str, card_id: str) -> CardRow | None:
        """A card of a conversation.

        Args:
            conversation_id: The conversation.
            card_id: The card.

        Returns:
            The card, or None.
        """
        log = self._logs.get(conversation_id)
        return None if log is None else log.cards.get(card_id)

    async def due_runs(self, now_ms: int, limit: int) -> Sequence[str]:
        """Conversations whose open run is due for recovery.

        Args:
            now_ms: The clock reading.
            limit: The most conversations to return.

        Returns:
            Their ids.
        """
        due = [row.id for row in self._rows.values() if is_due(row.state, now_ms)]
        return due[:limit]

    async def purge_conversation(self, conversation_id: str) -> None:
        """Delete a conversation with its log, turns and cards.

        Wakes the conversation's followers, who then find it gone. Does
        nothing when the conversation does not exist.

        Args:
            conversation_id: The conversation.
        """
        row = self._rows.pop(conversation_id, None)
        self._logs.pop(conversation_id, None)
        if row is None:
            return
        for caller_id, active in list(self._active.items()):
            active.difference_update([k for k in active if k[0] == conversation_id])
            if not active:
                del self._active[caller_id]
        if self._notifier is not None:
            # Followers wake now and find the conversation gone, instead of
            # waiting out their deadline.
            self._notifier.publish(conversation_id)


def _check_limit(limit: int) -> None:
    if limit < 0:
        msg = f"limit must not be negative, got {limit}"
        raise ValueError(msg)


def _order(row: ConversationRow) -> tuple[int, str]:
    # Most recently active first, ties broken by the greater id (§7.2).
    return (row.last_active_at, row.id)
