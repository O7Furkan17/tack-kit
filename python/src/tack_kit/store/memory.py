"""A store that keeps everything in this process's memory."""

from collections import deque
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace

from tack_kit.clock import Clock, SystemClock
from tack_kit.contract import EventRecord
from tack_kit.contract.wire import JsonObject
from tack_kit.ids import Uuid7Ids
from tack_kit.log.clean import CleanStarts
from tack_kit.log.kernel import Plan, StoredRecord, View
from tack_kit.log.state import CardRow, ConversationState, TurnRow
from tack_kit.store.base import (
    CREATE_WINDOW_MS,
    ConversationNotFoundError,
    ConversationRow,
    CreateLimitedError,
    LogPage,
    Need,
    Step,
    TailPage,
    is_active,
    is_due,
    open_run_seq,
    view_keys,
)
from tack_kit.store.notify import Notifier
from tack_kit.store.rebuild import rebuild


class _Log:
    def __init__(self) -> None:
        self.records: list[StoredRecord] = []
        self.turns: dict[str, TurnRow] = {}
        self.client_turns: dict[str, str] = {}
        self.cards: dict[str, CardRow] = {}
        self.starts = CleanStarts()

    def append(self, records: Sequence[StoredRecord]) -> None:
        self.records += records
        for record in records:
            self.starts.add(record.seq, record.data)


class MemoryStore:
    """Keeps conversations in memory.

    A transaction never yields to the event loop, so it is atomic without a lock.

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
        # Running and queued user turns by caller, as (conversation, turn).
        self._active: dict[str, set[tuple[str, str]]] = {}
        # The createdAt of each caller's conversations in the create window.
        self._created: dict[str, deque[int]] = {}

    @property
    def clock(self) -> Clock:
        """The clock every timestamp of this store comes from."""
        return self._clock

    async def create_conversation(
        self,
        caller_id: str,
        scope: str,
        context: JsonObject | None,
        *,
        per_minute: int | None = None,
    ) -> ConversationRow:
        """Create a conversation with an empty log."""
        return self._create(caller_id, scope, context, per_minute)

    def _create(
        self,
        caller_id: str,
        scope: str,
        context: JsonObject | None,
        per_minute: int | None,
    ) -> ConversationRow:
        now = self._clock.now_ms()
        created = self._created.setdefault(caller_id, deque())
        while created and created[0] <= now - CREATE_WINDOW_MS:
            created.popleft()
        if per_minute is not None and len(created) >= per_minute:
            # The create succeeds once all but per_minute - 1 have left the window.
            oldest = created[len(created) - per_minute]
            raise CreateLimitedError(oldest + CREATE_WINDOW_MS - now)
        created.append(now)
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

    async def restore(
        self,
        conversation_id: str,
        *,
        caller_id: str,
        scope: str,
        context: JsonObject | None,
        created_at: int,
        records: Sequence[EventRecord],
        append_starts: Collection[int] = (),
    ) -> ConversationRow:
        """Add a conversation with an existing log, such as one exported before.

        The turns and cards are rebuilt from the log. An open run has no worker,
        so its lease counts as expired: the sweep or the next request that
        touches the conversation ends it.

        Args:
            conversation_id: Its id; it must not exist yet.
            caller_id: Its owner.
            scope: Its scope.
            context: Its context.
            created_at: Its `createdAt`.
            records: Its log, in `seq` order from 1.
            append_starts: The `seq` of each append that starts in the same
                millisecond as the one before it; without them, such appends
                are read as one and may break a rule.

        Returns:
            The conversation.

        Raises:
            ValueError: The id is taken.
            LogViolationError: The log breaks a rule of the contract.
        """
        if conversation_id in self._rows:
            msg = f"conversation {conversation_id} exists"
            raise ValueError(msg)
        rebuilt = rebuild(
            records,
            caller_id=caller_id,
            created_at=created_at,
            append_starts=append_starts,
        )
        row = ConversationRow(
            id=conversation_id,
            caller_id=caller_id,
            scope=scope,
            context=context,
            title=None,
            created_at=created_at,
            last_active_at=rebuilt.last_active_at,
            state=rebuilt.state,
            open_run_seq=rebuilt.open_run_seq,
        )
        log = _Log()
        log.append(rebuilt.records)
        log.cards = dict(rebuilt.cards)
        self._rows[row.id] = row
        self._logs[row.id] = log
        for turn in rebuilt.turns.values():
            log.turns[turn.turn_id] = turn
            if turn.info.source != "server":
                log.client_turns[turn.info.client_turn_id] = turn.turn_id
            self._track(row.id, turn)
        return row

    async def get_or_create_current(
        self,
        caller_id: str,
        scope: str,
        context: JsonObject | None,
        *,
        per_minute: int | None = None,
    ) -> tuple[ConversationRow, bool]:
        """Return the caller's current conversation in a scope, or create one."""
        # No await before the create, so racing calls share one conversation.
        current = self._current(caller_id, scope)
        if current is not None:
            return current, False
        return self._create(caller_id, scope, context, per_minute), True

    async def find_current(self, caller_id: str, scope: str) -> ConversationRow | None:
        """The caller's current conversation in a scope."""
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
        """A conversation of the caller."""
        row = self._rows.get(conversation_id)
        return row if row is not None and row.caller_id == caller_id else None

    async def set_title(self, conversation_id: str, title: str) -> None:
        """Set a conversation's title."""
        row = self._rows.get(conversation_id)
        if row is not None:
            self._rows[conversation_id] = replace(row, title=title)

    async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
        """Decide one command and commit it.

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
        # Whatever can refuse the plan runs before the first write, and nothing
        # awaits after it.
        run_seq = open_run_seq(row, plan)
        log.append(plan.append)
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
        self, conversation_id: str, after: int, limit: int, before: int | None = None
    ) -> LogPage | None:
        """Read records after a cursor and below `before`.

        Raises:
            ValueError: `limit` is negative.
        """
        _check_limit(limit)
        row = self._rows.get(conversation_id)
        log = self._logs.get(conversation_id)
        if row is None or log is None:
            return None
        records, more = _slice(log.records, max(after, 0), limit, before)
        return LogPage(
            records=records,
            has_more=more,
            last_seq=row.state.last_seq,
            archived=row.state.archived,
        )

    async def read_tail(
        self, conversation_id: str, turns: int, before: int | None, limit: int
    ) -> TailPage | None:
        """Read from the clean start at or before the `turns`-th last run start.

        Raises:
            ValueError: `limit` is negative or `turns` is below 1.
        """
        _check_limit(limit)
        if turns < 1:
            msg = f"turns must be at least 1, got {turns}"
            raise ValueError(msg)
        row = self._rows.get(conversation_id)
        log = self._logs.get(conversation_id)
        if row is None or log is None:
            return None
        end = len(log.records) + 1 if before is None else before
        start = log.starts.start_for(turns, end)
        records, more = _slice(log.records, start - 1, limit, end)
        return TailPage(
            start=start,
            records=records,
            has_more=more,
            last_seq=row.state.last_seq,
            archived=row.state.archived,
        )

    async def get_turn(self, conversation_id: str, turn_id: str) -> TurnRow | None:
        """A turn of a conversation."""
        log = self._logs.get(conversation_id)
        return None if log is None else log.turns.get(turn_id)

    async def get_card(self, conversation_id: str, card_id: str) -> CardRow | None:
        """A card of a conversation."""
        log = self._logs.get(conversation_id)
        return None if log is None else log.cards.get(card_id)

    async def due_runs(self, now_ms: int, limit: int) -> Sequence[str]:
        """Conversations whose open run is due for recovery."""
        due = [row.id for row in self._rows.values() if is_due(row.state, now_ms)]
        return due[:limit]

    async def purge_conversation(self, conversation_id: str) -> None:
        """Delete a conversation and wake its followers."""
        row = self._rows.pop(conversation_id, None)
        self._logs.pop(conversation_id, None)
        if row is None:
            return
        for caller_id, active in list(self._active.items()):
            active.difference_update([k for k in active if k[0] == conversation_id])
            if not active:
                del self._active[caller_id]
        if self._notifier is not None:
            self._notifier.publish(conversation_id)


def _slice(
    records: list[StoredRecord], after: int, limit: int, before: int | None
) -> tuple[tuple[StoredRecord, ...], bool]:
    # Seqs run from 1 without gaps, so record n sits at index n - 1.
    end = len(records) if before is None else min(max(before - 1, 0), len(records))
    start = min(after, end)
    page = tuple(records[start : min(start + limit, end)])
    return page, start + len(page) < end


def _check_limit(limit: int) -> None:
    if limit < 0:
        msg = f"limit must not be negative, got {limit}"
        raise ValueError(msg)


def _order(row: ConversationRow) -> tuple[int, str]:
    # CONTRACT.md §7.2.
    return (row.last_active_at, row.id)
