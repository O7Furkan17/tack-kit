"""Checks every append against the ordering rules before it is written.

A refused append is a server bug or an app event the contract forbids
(CONTRACT.md §5.6 rule 23). Unique ids are left to the store.
"""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Final, Literal

from pydantic_core import to_json

from tack_kit.contract import (
    CONVERSATION_ARCHIVED,
    RESERVED_CUSTOM_PREFIX,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    ActivitySnapshot,
    AnsweredCard,
    CardSource,
    ChatEvent,
    Custom,
    EventRecord,
    OpenCard,
    RunError,
    RunFinished,
    RunInfo,
    RunStarted,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
    TextSource,
    ToolCallEnd,
    ToolCallResult,
    ToolCallStart,
    TurnDequeuedValue,
    TurnQueuedValue,
    TurnSentNowValue,
)
from tack_kit.log.state import CardRow, ConversationState, OpenRun, QueueEntry, Source

RULES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "seq": "seq adds exactly 1 per record (§3.2)",
        "timestamp": "an append has one timestamp, never below the last one (§2.4)",
        "archived": "nothing is appended after an archive (rule 13)",
        "outside_run": "every event lies inside a run (rule 4)",
        "run_open": "runs never nest or overlap (rule 5)",
        "queue_order": "queued turns start first in, first out, as queued (rule 6)",
        "unannounced_turn": "a user turn accepted behind a run is queued (rule 6)",
        "queue_start": "the next queued turn starts in the terminal append (rule 6)",
        "paused": "when no waiting user turn is sent, a cancel of the running "
        "turn starts none; a paused queue starts at its first user turn, and "
        "until then only server runs of their own are written (rule 6)",
        "queue": "a turn waits once, and only a waiting text or intent turn is "
        "cancelled (rule 12)",
        "steered": "a run takes queued text turns from the head of the queue "
        "while no message is open, each notice followed by its user message "
        "(§5.2)",
        "sent_now": "a send now names a queued text turn not yet sent, with "
        "only text turns ahead of it, as the first record of its append; the "
        "next run is the sent turns', the others joining it as it starts (§7.5)",
        "wrong_run": "RUN_FINISHED names the open run (rule 7)",
        "items_open": "every open item is closed before the run ends (rule 17)",
        "closing_order": "open tool calls close in the order they started, then "
        "the message (rule 17)",
        "dequeue_order": "an append dequeues before it closes an item (rules 11, 13)",
        "recovery_first": "recovery comes before an acceptance (rule 11)",
        "retryable": "a library RUN_ERROR code is written retryable (§9.3)",
        "timeout_stamp": (
            "turn_timeout is stamped more than the run's maxSeconds after its "
            "RUN_STARTED (§2.4)"
        ),
        "message_overlap": "text messages never overlap (rule 14)",
        "message_not_open": "content and end name the open message (rule 14)",
        "user_text": "a user message is the input of a text turn: START, one "
        "CONTENT and END after its RUN_STARTED (§5.2)",
        "tool_open": "a tool call starts once (rule 15)",
        "tool_not_open": "TOOL_CALL_END names an open tool call (rule 15)",
        "tool_result": "TOOL_CALL_RESULT follows its TOOL_CALL_END in one append "
        "(rule 15)",
        "parent": "parentMessageId names the open assistant message (rule 16)",
        "card_first": "a card opens once, with its first snapshot (rule 21)",
        "card_kind_open": "one open card per kind (rule 20)",
        "card_expiry": "a card expires in the append that opens a newer card of "
        "its kind (rule 20)",
        "card_not_open": "a final snapshot follows the card's open one (rule 21)",
        "card_kind": "a card keeps the kind of its first snapshot (rule 21)",
        "card_content": "a card keeps the actions and data of its first snapshot "
        "(§6.2)",
        "answered_card": "an answered snapshot is written with its answer's "
        "acceptance (§5.2)",
        "inside_message": "an app event, or an open or expired card snapshot, is "
        "never written inside a text message (rule 22)",
        "reserved_name": "an app CUSTOM name never starts with tack-kit. (rule 23)",
        "archive_dequeue_order": "an archive dequeues the waiting turns oldest "
        "first (rule 13)",
        "archive_form": "an archive is one append: dequeues, closing records, "
        "conversation_archived, RUN_FINISHED (rule 13)",
        "archive_outcome": "an archive succeeds as its own run and cancels a "
        "running one (rule 13)",
        "record_size": "a serialized record is at most 65 536 bytes (§2.7)",
        "card_size": "a card's final snapshot, answered or expired, fits one "
        "record (§2.7, rules 20 and 21)",
        "custom_size": "an app CUSTOM value is at most 16 384 bytes (§2.7)",
    }
)
"""Every rule a refused append names, with the sentence it stands for.

The size rules are checked where a record is serialized
(`tack_kit.log.kernel`), not here.
"""

_LIBRARY_ERRORS: Final = frozenset({"turn_failed", "turn_lost", "turn_timeout"})


class LogViolationError(Exception):
    """An append the contract forbids; `rule` is a key of `RULES`."""

    def __init__(self, rule: str) -> None:
        """Create the error for a key of `RULES`."""
        super().__init__(f"{rule}: {RULES[rule]}")
        self.rule = rule


@dataclass(frozen=True)
class Applied:
    """What an append leaves behind.

    Attributes:
        state: The state after the append. A run it started has no lease yet.
        cards: The cards the append opened or closed, by id.
    """

    state: ConversationState
    cards: Mapping[str, CardRow]


def _steers(event: ChatEvent, turn_id: str) -> bool:
    if not (isinstance(event, Custom) and event.name == TURN_DEQUEUED):
        return False
    value = event.value
    return (
        isinstance(value, dict)
        and value.get("turnId") == turn_id
        and value.get("reason") == "steered"
    )


def _is_closing(event: ChatEvent) -> bool:
    return isinstance(event, ToolCallEnd | TextMessageEnd)


class _Append:
    def __init__(
        self,
        state: ConversationState,
        cards: Mapping[str, CardRow],
        writer: Literal["library", "app"],
        rebuilt: bool,
    ) -> None:
        self._before = state
        self._writer = writer
        self._rebuilt = rebuilt
        self._run = state.run
        self._message = state.message
        self._tools = list(state.tools)
        self._open_cards = dict(state.open_cards)
        self._queue = list(state.queue)
        self._paused = state.paused
        # A cancel in this append paused the queue, so no turn may start.
        self._paused_here = False
        # A run of its own, opened while paused, holds only its notices and
        # ends in this append (§5.3 rule 11, §5.4 rules 12-13).
        self._own_run = False
        self._archived = False
        self._changed: dict[str, CardRow] = {}
        self._known = cards
        # The rule the next event must meet, with its test.
        self._owed: tuple[str, Callable[[ChatEvent], bool]] | None = None
        self._count = 0
        self._user_message = False
        self._run_started_here = False
        self._queued_here = False
        self._closed_here = False
        self._cancelled_here = False
        self._archive_dequeued = False
        self._archive_dequeues = 0
        # Sent turns that must join the run this append started (§7.5).
        self._joining: list[str] = []
        # Rule 17 orders only the items open before the append.
        self._closed_tools: list[str] = []
        self._message_closed = False
        self._tool_closed_late = False

    def add(self, event: ChatEvent) -> None:
        owed, self._owed = self._owed, None
        if owed is not None and not owed[1](event):
            raise LogViolationError(owed[0])
        if self._archived and self._run is None:
            raise LogViolationError("archived")
        self._count += 1
        if self._own_run and self._run is not None and not _own_run_event(event):
            raise LogViolationError("paused")
        if isinstance(event, RunStarted):
            self._run_started(event)
            return
        if self._run is None:
            raise LogViolationError("outside_run")
        match event:
            case RunFinished() | RunError():
                self._terminal(event)
            case TextMessageStart():
                self._message_start(event, owed is not None)
            case TextMessageContent() | TextMessageEnd():
                self._message_part(event)
            case ToolCallStart():
                if event.tool_call_id in self._tools:
                    raise LogViolationError("tool_open")
                if event.parent_message_id not in (None, self._message):
                    raise LogViolationError("parent")
                self._tools.append(event.tool_call_id)
            case ToolCallEnd():
                self._tool_end(event.tool_call_id)
            case ToolCallResult():
                if owed is None:
                    raise LogViolationError("tool_result")
            case ActivitySnapshot():
                self._card(event, owed is not None)
            case Custom():
                self._custom(event)
        self._closed_here = self._closed_here or _is_closing(event)

    def close(self, timestamp: int) -> Applied:
        if self._owed is not None:
            raise LogViolationError(self._owed[0])
        if self._archive_dequeued and not self._archived:
            raise LogViolationError("archive_form")
        if self._own_run and self._run is not None:
            raise LogViolationError("paused")
        state = ConversationState(
            last_ts=timestamp,
            last_seq=self._before.last_seq + self._count,
            archived=self._archived,
            run=self._run,
            message=self._message,
            tools=tuple(self._tools),
            open_cards=self._open_cards,
            queue=tuple(self._queue),
            paused=self._paused,
        )
        return Applied(state, self._changed)

    def _owe_answer(self, source: CardSource) -> None:
        def answers(event: ChatEvent) -> bool:
            return (
                isinstance(event, ActivitySnapshot)
                and isinstance(event.content, AnsweredCard)
                and event.message_id == source.card_id
                and event.content.action == source.action
            )

        self._owed = ("answered_card", answers)

    def _run_started(self, event: RunStarted) -> None:
        info = event.metadata.tack_kit
        if self._run is not None:
            raise LogViolationError("run_open")
        if self._paused:
            self._resume(event.run_id, info.source)
            self._open(event, info)
            return
        sent = [entry for entry in self._queue if entry.sent]
        if sent:
            # Sent turns start ahead of everything else, together (§7.5).
            if (event.run_id, info.source) != (sent[0].turn_id, sent[0].source):
                raise LogViolationError("sent_now")
            self._queue.remove(sent[0])
            self._joining = [entry.turn_id for entry in sent[1:]]
        elif any(entry.turn_id == event.run_id for entry in self._queue):
            head = self._queue[0]
            if (head.turn_id, head.source) != (event.run_id, info.source):
                raise LogViolationError("queue_order")
            del self._queue[0]
        elif self._queue:
            if info.source != "server":
                raise LogViolationError("unannounced_turn")
            # A rebuilt state does not list waiting server runs (rule 8).
            if not self._rebuilt:
                raise LogViolationError("queue_order")
        elif isinstance(info, CardSource):
            self._owe_answer(info)
        self._open(event, info)

    def _resume(self, run_id: str, source: Source) -> None:
        if self._paused_here:
            raise LogViolationError("paused")
        users = [entry for entry in self._queue if entry.source != "server"]
        if all(entry.turn_id != run_id for entry in self._queue):
            # A run of its own, which leaves the queue paused (rule 6).
            if source != "server":
                raise LogViolationError("unannounced_turn")
            self._own_run = True
            return
        sent = [entry for entry in users if entry.sent]
        first = sent[0] if sent else users[0]
        if (first.turn_id, first.source) != (run_id, source):
            raise LogViolationError("paused")
        self._queue.remove(first)
        self._joining = [entry.turn_id for entry in sent[1:]]
        self._paused = False

    def _open(self, event: RunStarted, info: RunInfo) -> None:
        if isinstance(info, TextSource):
            self._owed = (
                "user_text",
                lambda e: isinstance(e, TextMessageStart) and e.role == "user",
            )
        deadline = event.timestamp + info.max_seconds * 1000
        self._run = OpenRun(event.run_id, info.source, event.timestamp, deadline)
        self._run_started_here = True

    def _terminal(self, event: RunFinished | RunError) -> None:
        assert self._run is not None
        if isinstance(event, RunFinished) and event.run_id != self._run.turn_id:
            raise LogViolationError("wrong_run")
        if self._message is not None or self._tools:
            raise LogViolationError("items_open")
        if self._closed_tools != list(self._before.tools) or self._tool_closed_late:
            raise LogViolationError("closing_order")
        if self._queued_here:
            raise LogViolationError("recovery_first")
        if (
            isinstance(event, RunError)
            and event.code in _LIBRARY_ERRORS
            and not (event.metadata and event.metadata.tack_kit.retryable)
        ):
            raise LogViolationError("retryable")
        if (
            isinstance(event, RunError)
            and event.code == "turn_timeout"
            and event.timestamp <= self._run.deadline_ms
        ):
            raise LogViolationError("timeout_stamp")
        if self._archived:
            assert isinstance(event, RunFinished)
            if (event.outcome.type == "success") != self._run_started_here:
                raise LogViolationError("archive_outcome")
        self._run = None
        self._own_run = False
        users = [entry for entry in self._queue if entry.source != "server"]
        if self._paused:
            # A run of its own ended; the queue waits while user turns do.
            self._paused = bool(users)
        elif (
            isinstance(event, RunFinished)
            and event.outcome.type == "cancelled"
            and users
            and not any(entry.sent for entry in users)
        ):
            self._paused = self._paused_here = True
        if self._queue and not self._paused:
            self._owed = ("queue_start", lambda e: isinstance(e, RunStarted))

    def _message_start(self, event: TextMessageStart, owed: bool) -> None:
        if self._message is not None:
            raise LogViolationError("message_overlap")
        self._message = event.message_id
        if event.role == "user":
            if not owed:
                raise LogViolationError("user_text")
            self._user_message = True
            self._owed = ("user_text", lambda e: isinstance(e, TextMessageContent))

    def _message_part(self, event: TextMessageContent | TextMessageEnd) -> None:
        if event.message_id != self._message:
            raise LogViolationError("message_not_open")
        if isinstance(event, TextMessageContent):
            if self._user_message:
                self._owed = ("user_text", lambda e: isinstance(e, TextMessageEnd))
            return
        if event.message_id == self._before.message:
            self._message_closed = True
        joins = self._user_message and bool(self._joining)
        self._message = None
        self._user_message = False
        if joins:
            turn_id = self._joining[0]
            self._owed = ("sent_now", lambda e: _steers(e, turn_id))

    def _tool_end(self, tool_call_id: str) -> None:
        if tool_call_id not in self._tools:
            raise LogViolationError("tool_not_open")
        self._tools.remove(tool_call_id)
        if tool_call_id in self._before.tools:
            self._closed_tools.append(tool_call_id)
            self._tool_closed_late = self._tool_closed_late or self._message_closed
        self._owed = (
            "tool_result",
            lambda e: isinstance(e, ToolCallResult) and e.tool_call_id == tool_call_id,
        )

    def _card(self, event: ActivitySnapshot, owed: bool) -> None:
        card_id, kind, content = event.message_id, event.activity_type, event.content
        row = self._changed.get(card_id) or self._known.get(card_id)
        if isinstance(content, OpenCard):
            if row is not None:
                raise LogViolationError("card_first")
            if kind in self._open_cards:
                raise LogViolationError("card_kind_open")
            if self._message is not None:
                raise LogViolationError("inside_message")
            self._open_cards[kind] = card_id
            self._changed[card_id] = CardRow(card_id, kind, "open", content)
            return
        if row is None or row.state != "open":
            raise LogViolationError("card_not_open")
        if row.kind != kind:
            raise LogViolationError("card_kind")
        # Compared as JSON: Python holds 1 and True equal.
        if content.actions != row.opened.actions or to_json(content.data) != to_json(
            row.opened.data
        ):
            raise LogViolationError("card_content")
        if isinstance(content, AnsweredCard):
            if not owed:
                raise LogViolationError("answered_card")
        else:
            # The newer card that must follow is refused inside a message.
            self._owed = (
                "card_expiry",
                lambda e: isinstance(e, ActivitySnapshot) and e.activity_type == kind,
            )
        del self._open_cards[kind]
        self._changed[card_id] = replace(row, state=content.state)

    def _custom(self, event: Custom) -> None:
        if self._writer == "app" and event.name.startswith(RESERVED_CUSTOM_PREFIX):
            raise LogViolationError("reserved_name")
        if event.name == TURN_QUEUED:
            queued = TurnQueuedValue.model_validate(event.value)
            if any(entry.turn_id == queued.turn_id for entry in self._queue):
                raise LogViolationError("queue")
            self._queue.append(QueueEntry(queued.turn_id, queued.info.source))
            self._queued_here = True
            if isinstance(queued.info, CardSource):
                self._owe_answer(queued.info)
        elif event.name == TURN_DEQUEUED:
            self._dequeue(TurnDequeuedValue.model_validate(event.value))
        elif event.name == TURN_SENT_NOW:
            self._send_now(TurnSentNowValue.model_validate(event.value).turn_id)
        elif self._message is not None:
            raise LogViolationError("inside_message")
        elif event.name == CONVERSATION_ARCHIVED:
            assert self._run is not None
            if self._cancelled_here or any(e.source != "server" for e in self._queue):
                raise LogViolationError("archive_form")
            # An archive ends a run open before the append, or is its own server run
            # and nothing else.
            if self._run_started_here and (
                self._count != 2 + self._archive_dequeues
                or self._run.source != "server"
            ):
                raise LogViolationError("archive_form")
            # Held server runs are dropped without a notice (rule 13).
            self._queue.clear()
            self._archived = True
            self._owed = ("archive_form", lambda e: isinstance(e, RunFinished))

    def _dequeue(self, dequeued: TurnDequeuedValue) -> None:
        if dequeued.reason == "steered":
            self._steer(dequeued.turn_id, dequeued.message_id)
            return
        if self._closed_here:
            raise LogViolationError("dequeue_order")
        users = [entry for entry in self._queue if entry.source != "server"]
        entry = next((e for e in users if e.turn_id == dequeued.turn_id), None)
        if dequeued.reason == "archived":
            if entry is None or entry != users[0]:
                raise LogViolationError("archive_dequeue_order")
            self._archive_dequeued = True
            self._archive_dequeues += 1
        elif entry is None or entry.source == "card":
            raise LogViolationError("queue")
        else:
            self._cancelled_here = True
        self._queue.remove(entry)

    def _send_now(self, turn_id: str) -> None:
        # The notice opens its append (§7.5). Held server runs do not count.
        users: list[QueueEntry] = []
        for entry in self._queue:
            if entry.source != "server":
                users.append(entry)
                if entry.turn_id == turn_id:
                    break
        else:
            raise LogViolationError("sent_now")
        if (
            self._count != 1
            or users[-1].sent
            or any(entry.source != "text" for entry in users)
        ):
            raise LogViolationError("sent_now")
        names = {entry.turn_id for entry in users}
        self._queue = [
            replace(entry, sent=True) if entry.turn_id in names else entry
            for entry in self._queue
        ]

    def _steer(self, turn_id: str, message_id: str | None) -> None:
        assert self._run is not None
        # Only the head may be taken, which keeps the queue's order (§5.2).
        if self._message is not None:
            raise LogViolationError("steered")
        if self._joining:
            # The owed rule named this turn (§7.5).
            self._joining.pop(0)
            entry = next(e for e in self._queue if e.turn_id == turn_id)
        else:
            entry = self._queue[0] if self._queue else None
            if entry is None or (entry.turn_id, entry.source) != (turn_id, "text"):
                raise LogViolationError("steered")
        self._queue.remove(entry)
        self._run = replace(self._run, steered=(*self._run.steered, turn_id))
        self._owed = (
            "steered",
            lambda e: (
                isinstance(e, TextMessageStart)
                and e.role == "user"
                and e.message_id == message_id
            ),
        )


def _own_run_event(event: ChatEvent) -> bool:
    if isinstance(event, Custom):
        return event.name in (
            "tack-kit.turn_dequeued",
            "tack-kit.conversation_archived",
        )
    return isinstance(event, RunFinished) and event.outcome.type == "success"


def apply(
    state: ConversationState,
    cards: Mapping[str, CardRow],
    events: Sequence[ChatEvent],
    *,
    writer: Literal["library", "app"] = "library",
    rebuilt: bool = False,
) -> Applied:
    """Check one append and give the state it leaves.

    `cards` holds the card of every snapshot that is not the card's first. A
    `rebuilt` state cannot list waiting server runs, so it accepts one that starts
    ahead of a waiting turn.

    Raises:
        LogViolationError: If the append breaks a rule of `RULES`.
    """
    if not events:
        return Applied(state, {})
    if state.archived:
        raise LogViolationError("archived")
    timestamp = events[0].timestamp
    if timestamp < state.last_ts or any(e.timestamp != timestamp for e in events):
        raise LogViolationError("timestamp")
    append = _Append(state, cards, writer, rebuilt)
    for event in events:
        append.add(event)
    return append.close(timestamp)


def replay(
    records: Iterable[EventRecord],
    *,
    created_at: int = 0,
    append_starts: Collection[int] = (),
) -> ConversationState:
    """Rebuild a conversation's state from its log, checking every append.

    Records that share a timestamp are read as one append. Two appends may share
    one (§2.4), so name in `append_starts` the `seq` of each known start. The
    result has no leases and no held server runs.

    Raises:
        LogViolationError: If the log breaks a rule of `RULES`.
    """
    state = ConversationState(last_ts=created_at)
    cards: dict[str, CardRow] = {}
    append: list[ChatEvent] = []

    def flush() -> None:
        nonlocal state
        applied = apply(state, cards, append, rebuilt=True)
        state = applied.state
        cards.update(applied.cards)
        append.clear()

    for position, record in enumerate(records, start=1):
        if record.seq != position:
            raise LogViolationError("seq")
        if append and (
            record.event.timestamp != append[0].timestamp or record.seq in append_starts
        ):
            flush()
        append.append(record.event)
    flush()
    return state
