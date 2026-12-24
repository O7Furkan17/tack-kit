"""Decides what one command writes to a conversation.

`step` is a pure function from a conversation, loaded under its lock, to a `Plan`
the store commits whole (CONTRACT.md §5.2 to §5.4, §7.4).
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from pydantic import JsonValue, ValidationError

from tack_kit.contract import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    ActivitySnapshot,
    AnsweredCard,
    CardAction,
    CardContent,
    CardSource,
    ChatEvent,
    Custom,
    ExpiredCard,
    IntentSource,
    OpenCard,
    RunError,
    RunErrorInfo,
    RunErrorMeta,
    RunFinished,
    RunInfo,
    RunOutcome,
    RunStarted,
    RunStartedMeta,
    ServerSource,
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
    TurnStatus,
)
from tack_kit.contract.wire import MAX_SAFE_INTEGER, JsonObject, WireModel
from tack_kit.errors import RUN_ERRORS
from tack_kit.log import guard
from tack_kit.log.guard import LogViolationError
from tack_kit.log.serialize import compact_size, event_json, record_json
from tack_kit.log.state import CardRow, ConversationState, QueueEntry, TurnRow
from tack_kit.settings import Settings

MAX_RECORD_BYTES: Final = 65_536
"""The most bytes one serialized record may take (§2.7)."""

APP_VALUE_MAX_BYTES: Final = 16_384
"""The most bytes the value of an app CUSTOM event may take (§2.7)."""

# The `summary` limit of `AnsweredCard`.
_SUMMARY_MAX_CHARS: Final = 500


@dataclass(frozen=True)
class Accept:
    """A new text turn, intent or card answer (§5.2, §7.4).

    Attributes:
        info: What starts the turn, with the duration it runs with.
        refusal: The app's verdict on the intent or the arguments; None accepts.
        summary: The app's one-line summary of a card answer.
        requested_seconds: The duration the request names, which the app may
            shorten but never lengthen.
    """

    caller_id: str
    info: TextSource | IntentSource | CardSource
    meaning_hash: str
    text: str | None = None
    args: JsonObject | None = None
    page_context: JsonObject | None = None
    refusal: Literal["intent_unknown", "invalid_args"] | None = None
    summary: str | None = None
    requested_seconds: int | None = None


@dataclass(frozen=True)
class MessageStart:
    """Open an assistant message. Mints its id."""


@dataclass(frozen=True)
class Delta:
    """Append sanitized text that fits one record to the open message."""

    text: str


@dataclass(frozen=True)
class MessageEnd:
    """Close the open assistant message."""


@dataclass(frozen=True)
class ToolStart:
    """Start a tool call that has a status label. Mints its id.

    Attributes:
        in_message: Whether the call names the open message as its parent.
    """

    label: str
    in_message: bool = False


@dataclass(frozen=True)
class ToolEnd:
    """End a tool call."""

    tool_call_id: str


@dataclass(frozen=True)
class CardOpen:
    """Open a card, expiring the open card of its kind. Mints its id."""

    kind: str
    actions: tuple[CardAction, ...]
    data: JsonObject


@dataclass(frozen=True)
class AppEvent:
    """Write an app CUSTOM event.

    Attributes:
        value: Sanitized, and at most `APP_VALUE_MAX_BYTES` as JSON.
    """

    name: str
    value: JsonValue


EmitOp = MessageStart | Delta | MessageEnd | ToolStart | ToolEnd | CardOpen | AppEvent
"""One thing a handler writes."""


@dataclass(frozen=True)
class Emit:
    """A handler writes output, in one append."""

    turn_id: str
    ops: tuple[EmitOp, ...]


@dataclass(frozen=True)
class Steer:
    """A handler takes queued text turns into its run (§5.2).

    It takes them from the head of the queue and stops at the first turn of
    another kind.
    """

    turn_id: str


@dataclass(frozen=True)
class Finish:
    """A handler completes its turn."""

    turn_id: str


@dataclass(frozen=True)
class AppError:
    """An error an app ends its turn with (§9.3); `message` is shown to users."""

    code: str
    message: str
    retryable: bool | None = None


@dataclass(frozen=True)
class Fail:
    """A handler fails its turn; `error` is None when it crashed."""

    turn_id: str
    error: AppError | None = None


@dataclass(frozen=True)
class Renew:
    """A handler's heartbeat."""

    turn_id: str


@dataclass(frozen=True)
class Cancel:
    """A request to cancel a turn (§5.4 rule 12)."""

    turn_id: str


@dataclass(frozen=True)
class SendNow:
    """A request that a queued turn go out now (§7.5).

    Attributes:
        steers: Whether the open run's handler takes queued text turns (§5.2).
    """

    turn_id: str
    steers: bool = False


@dataclass(frozen=True)
class Archive:
    """A request to archive the conversation (§5.4 rule 13)."""


@dataclass(frozen=True)
class Recover:
    """Write the recovery that is due and nothing else."""


@dataclass(frozen=True)
class StartServerRun:
    """The server asks for a run of its own (§5.1 rule 8).

    Attributes:
        max_seconds: None means `turn_seconds_default`.
        key: The merge key. While a run of the same job and key is held, the
            request only updates its arguments and duration. None never merges.
    """

    job: str
    args: JsonObject | None = None
    max_seconds: int | None = None
    key: str | None = None


@dataclass(frozen=True)
class WithdrawServerRun:
    """The server withdraws a held run of its own (§5.1 rule 8).

    The answer is `Cancelled`, or `Done` when none is held.
    """

    job: str
    key: str


Command = (
    Accept
    | Emit
    | Steer
    | Finish
    | Fail
    | Renew
    | Cancel
    | SendNow
    | Archive
    | Recover
    | StartServerRun
    | WithdrawServerRun
)
"""Everything that can happen to a conversation."""


@dataclass(frozen=True)
class Accepted:
    """A turn was accepted, now or by an earlier request.

    Attributes:
        created: False for a replay or a merged server run.
    """

    turn_id: str
    status: TurnStatus
    created: bool = True


@dataclass(frozen=True)
class Refused:
    """The command wrote nothing of its own.

    Attributes:
        code: A code of §9.2, or `server_runs_full`.
    """

    code: str


@dataclass(frozen=True)
class Fenced:
    """The handler's turn is no longer the open run; the handler must stop."""


@dataclass(frozen=True)
class Emitted:
    """A handler's output is in the log; `ids` are the minted ids in order."""

    ids: tuple[str, ...]


@dataclass(frozen=True)
class Cancelled:
    """The answer to a cancel or a withdrawal, with the turn's new status."""

    status: TurnStatus


@dataclass(frozen=True)
class SteeredTurn:
    """One turn a handler took into its run.

    Attributes:
        page_context: Handed over once; the turn's row drops it (§2.9 rule 10).
    """

    turn_id: str
    text: str
    page_context: JsonObject | None


@dataclass(frozen=True)
class Steered:
    """The turns a handler took into its run, in queue order."""

    turns: tuple[SteeredTurn, ...]


@dataclass(frozen=True)
class SentNow:
    """The answer to a send now, with the turn's new status."""

    status: TurnStatus


@dataclass(frozen=True)
class Done:
    """The command took effect and has nothing to report."""


Outcome = Accepted | Refused | Fenced | Emitted | Steered | Cancelled | SentNow | Done
"""What a command came to."""


@dataclass(frozen=True)
class View:
    """A conversation as the store loads it for one command.

    Attributes:
        turns: The turns `view_keys` names, by id.
        cards: The cards `view_keys` names, by id.
        replayed: The turn that has the command's `clientTurnId`, if any.
        active_turns: The caller's running and queued user turns everywhere.
    """

    conversation_id: str
    state: ConversationState
    turns: Mapping[str, TurnRow]
    cards: Mapping[str, CardRow]
    replayed: TurnRow | None = None
    active_turns: int = 0


@dataclass(frozen=True)
class StoredRecord:
    """A record ready for the log."""

    seq: int
    data: bytes


@dataclass(frozen=True)
class Plan:
    """What the store commits for one command, all or nothing.

    Attributes:
        append: The records to append; may be empty.
        turns: The turns to insert or replace.
        forget: Server runs that never started, to delete (§5.4 rule 12).
        cards: The cards to insert or replace.
        last_active_at: Set when a turn was accepted (§2.4).
        dispatch: The turn whose handler to start.
        joined: The sent turns that joined the dispatched run (§7.5).
        stop: The turn whose handler to stop.
        urge: The turn whose handler to ask to take queued text turns (§7.5).
        result: The answer to the command.
    """

    append: tuple[StoredRecord, ...]
    state: ConversationState
    turns: tuple[TurnRow, ...]
    forget: tuple[str, ...]
    cards: tuple[CardRow, ...]
    last_active_at: int | None
    dispatch: str | None
    joined: tuple[SteeredTurn, ...]
    stop: str | None
    urge: str | None
    result: Outcome


_ENDED: Final = ("succeeded", "cancelled", "failed")


def _fits(event: ChatEvent) -> bool:
    # Measured at the longest seq, so it fits at any (§2.7).
    record = record_json(MAX_SAFE_INTEGER, event_json(event))
    return len(record) <= MAX_RECORD_BYTES


def _longest_answer(card: OpenCard) -> AnsweredCard:
    # The longest final snapshot: U+0001 takes six bytes in JSON (§2.5).
    return AnsweredCard(
        actions=card.actions,
        data=card.data,
        action=max((action.id for action in card.actions), key=len),
        summary=chr(1) * _SUMMARY_MAX_CHARS,
    )


class _Step:
    def __init__(
        self, view: View, now_ms: int, ids: Callable[[], str], settings: Settings
    ) -> None:
        self._view = view
        self._now = now_ms
        self._ids = ids
        self._settings = settings
        # One clock reading stamps the whole append (§2.4).
        self._ts = max(view.state.last_ts, now_ms)
        self._state = view.state
        # The state the guard reads this step's append against.
        self._before = view.state
        self._events: list[ChatEvent] = []
        self._turns: dict[str, TurnRow] = {}
        self._forget: list[str] = []
        self._cards: Mapping[str, CardRow] = {}
        self._leases: dict[str, int] = {}
        self._last_active: int | None = None
        self._dispatch: str | None = None
        self._joined: list[SteeredTurn] = []
        self._stop: str | None = None
        self._urge: str | None = None

    def plan(self, result: Outcome) -> Plan:
        first = self._view.state.last_seq + 1
        records: list[StoredRecord] = []
        for seq, event in enumerate(self._events, start=first):
            data = event_json(event)
            if len(record_json(seq, data)) > MAX_RECORD_BYTES:
                raise LogViolationError("record_size")
            records.append(StoredRecord(seq, data))
        return Plan(
            append=tuple(records),
            state=self._state,
            turns=tuple(self._turns.values()),
            forget=tuple(self._forget),
            cards=tuple(self._cards.values()),
            last_active_at=self._last_active,
            dispatch=self._dispatch,
            joined=tuple(self._joined),
            stop=self._stop,
            urge=self._urge,
            result=result,
        )

    def _write(
        self, events: Sequence[ChatEvent], writer: Literal["library", "app"] = "library"
    ) -> None:
        # A command writes one append, so the guard rereads it whole.
        if not events:
            return
        self._events += events
        applied = guard.apply(
            self._before, self._view.cards, self._events, writer=writer
        )
        self._cards = applied.cards
        self._state = applied.state
        run = self._state.run
        if run is not None and run.turn_id in self._leases:
            self._lease(self._leases[run.turn_id])

    def _lease(self, expires_ms: int) -> None:
        run = self._state.run
        assert run is not None
        self._leases[run.turn_id] = expires_ms
        self._state = replace(
            self._state, run=replace(run, lease_expires_ms=expires_ms)
        )

    def _take_lease(self) -> None:
        # Rule 11.
        self._lease(self._now + self._settings.lease_ttl_ms)

    def _turn(self, turn_id: str) -> TurnRow:
        return self._turns.get(turn_id) or self._view.turns[turn_id]

    def _end_turn(self, turn_id: str, status: TurnStatus) -> None:
        # The page context is deleted when its turn ends or is dequeued (§7.4).
        self._turns[turn_id] = replace(
            self._turn(turn_id), status=status, page_context=None
        )

    def _custom(self, name: str, value: WireModel) -> Custom:
        return Custom(
            timestamp=self._ts, name=name, value=value.model_dump(mode="json")
        )

    def _snapshot(self, card: CardRow, content: CardContent) -> ActivitySnapshot:
        return ActivitySnapshot(
            timestamp=self._ts,
            message_id=card.card_id,
            activity_type=card.kind,
            content=content,
        )

    def _run_finished(
        self, turn_id: str, outcome: Literal["success", "cancelled"]
    ) -> RunFinished:
        return RunFinished(
            timestamp=self._ts,
            thread_id=self._view.conversation_id,
            run_id=turn_id,
            outcome=RunOutcome(type=outcome),
        )

    def _library_error(self, code: str) -> RunError:
        return RunError(
            timestamp=self._ts,
            code=code,
            message=RUN_ERRORS[code],
            metadata=RunErrorMeta(tack_kit=RunErrorInfo(retryable=True)),
        )

    def _run_started(self, row: TurnRow) -> RunStarted:
        return RunStarted(
            timestamp=self._ts,
            thread_id=self._view.conversation_id,
            run_id=row.turn_id,
            metadata=RunStartedMeta(tack_kit=row.info),
        )

    def _begin(self, row: TurnRow) -> list[ChatEvent]:
        # The caller dispatches the handler (§5.2, rule 11).
        self._turns[row.turn_id] = replace(row, status="running")
        self._dispatch = row.turn_id
        events: list[ChatEvent] = [self._run_started(row)]
        if row.text is not None:
            message_id = self._ids()
            events += [
                TextMessageStart(
                    timestamp=self._ts, message_id=message_id, role="user"
                ),
                TextMessageContent(
                    timestamp=self._ts, message_id=message_id, delta=row.text
                ),
                TextMessageEnd(timestamp=self._ts, message_id=message_id),
            ]
        return events

    def _take(self, row: TurnRow) -> tuple[list[ChatEvent], SteeredTurn]:
        # The notice, then the text as a user message (§5.2).
        assert row.text is not None
        message_id = self._ids()
        notice = TurnDequeuedValue(
            turn_id=row.turn_id, reason="steered", message_id=message_id
        )
        # The handler gets the page context once (§2.9 rule 10).
        self._turns[row.turn_id] = replace(row, status="running", page_context=None)
        events: list[ChatEvent] = [
            self._custom(TURN_DEQUEUED, notice),
            TextMessageStart(timestamp=self._ts, message_id=message_id, role="user"),
            TextMessageContent(
                timestamp=self._ts, message_id=message_id, delta=row.text
            ),
            TextMessageEnd(timestamp=self._ts, message_id=message_id),
        ]
        return events, SteeredTurn(row.turn_id, row.text, row.page_context)

    def _end_run(
        self,
        end: Sequence[ChatEvent],
        status: TurnStatus,
        *,
        first: Sequence[ChatEvent] = (),
        stop: bool = True,
        advance: bool = True,
        pause: bool = False,
    ) -> None:
        # Rule 17 orders the closings; rule 6 starts the next turn here.
        run = self._state.run
        assert run is not None
        events: list[ChatEvent] = [*first]
        for tool_call_id in self._state.tools:
            events += [
                ToolCallEnd(timestamp=self._ts, tool_call_id=tool_call_id),
                ToolCallResult(
                    timestamp=self._ts,
                    message_id=self._ids(),
                    tool_call_id=tool_call_id,
                    content="",
                ),
            ]
        if self._state.message is not None:
            events.append(
                TextMessageEnd(timestamp=self._ts, message_id=self._state.message)
            )
        events += end
        # A steered turn has the status of the run it joined (§5.3).
        for turn_id in (run.turn_id, *run.steered):
            self._end_turn(turn_id, status)
        if stop:
            self._stop = run.turn_id
        queue = self._state.queue
        users = [entry for entry in queue if entry.source != "server"]
        if pause and users and not any(entry.sent for entry in users):
            # Stop holds the waiting user turns (rule 6).
            advance = False
        started = advance and bool(queue)
        if started:
            events += self._start_queue(queue, paused=False)
        self._write(events)
        if started:
            self._take_lease()

    def _start_queue(
        self, queue: Sequence[QueueEntry], *, paused: bool
    ) -> list[ChatEvent]:
        # Sent turns start together, ahead of held server runs (§7.5); a paused
        # queue starts at its first user turn (rule 6).
        sent = [entry for entry in queue if entry.sent]
        users = [entry for entry in queue if entry.source != "server"]
        if sent:
            starts = sent[0]
        elif paused:
            starts = users[0]
        else:
            starts = queue[0]
        events = self._begin(self._turn(starts.turn_id))
        self._joined = []
        for entry in sent[1:]:
            joining, joined = self._take(self._turn(entry.turn_id))
            events += joining
            self._joined.append(joined)
        return events

    def _own_run(self, events: Sequence[ChatEvent], removed: Collection[str]) -> None:
        # Inside the open run, or a server run of its own while paused (rule 6).
        if self._state.run is not None:
            self._write(events)
            return
        # It has no handler and no lease (rule 11).
        info = ServerSource(max_seconds=self._settings.turn_seconds_default)
        row = TurnRow(self._ids(), info, "succeeded")
        self._turns[row.turn_id] = row
        finished = self._run_finished(row.turn_id, "success")
        own = [self._run_started(row), *events, finished]
        left = [e for e in self._state.queue if e.turn_id not in removed]
        # Once no user turn waits, the next held server run starts (rule 6).
        started = bool(left) and all(e.source == "server" for e in left)
        if started:
            own += self._start_queue(left, paused=False)
        self._write(own)
        if started:
            self._take_lease()

    def _within_longest(self, max_seconds: int) -> None:
        # Checked only here: a queued run keeps its duration (§2.7).
        if max_seconds > self._settings.turn_max_seconds:
            raise ValueError(
                f"a run of {max_seconds} s is longer than turn_max_seconds "
                f"({self._settings.turn_max_seconds} s)"
            )

    def _recover(self) -> None:
        # Rule 11: the code names the first cause.
        run = self._state.run
        if run is None:
            return
        deadline = run.deadline_ms
        if self._now < run.lease_expires_ms and self._now <= deadline:
            return
        code = "turn_timeout" if deadline < run.lease_expires_ms else "turn_lost"
        self._end_run([self._library_error(code)], "failed")

    def _fenced(self, turn_id: str) -> bool:
        # Recovery ends an expired run, so one still open is live (rule 7).
        self._recover()
        return self._state.run is None or self._state.run.turn_id != turn_id

    def accept(self, cmd: Accept) -> Outcome:
        self._within_longest(cmd.info.max_seconds)
        requested = cmd.requested_seconds
        if requested is not None and cmd.info.max_seconds > requested:
            # The app may shorten a named duration, never lengthen it (§2.7).
            raise ValueError(
                f"a run of {cmd.info.max_seconds} s is longer than the request "
                f"names ({requested} s)"
            )
        self._recover()
        info = cmd.info
        known = self._view.replayed
        if known is not None:
            if (known.info.source, known.meaning_hash) != (
                info.source,
                cmd.meaning_hash,
            ):
                return Refused("idempotency_conflict")
            status = self._turns.get(known.turn_id, known).status
            return Accepted(known.turn_id, status, created=False)
        if self._state.archived:
            return Refused("conversation_archived")
        answer: list[ChatEvent] = []
        if isinstance(info, CardSource):
            card = self._view.cards.get(info.card_id)
            if card is None:
                return Refused("card_not_found")
            if card.state != "open":
                return Refused(f"card_{card.state}")
            if all(action.id != info.action for action in card.opened.actions):
                return Refused("card_action_unknown")
            answered = AnsweredCard(
                actions=card.opened.actions,
                data=card.opened.data,
                action=info.action,
                summary=cmd.summary,
            )
            answer = [self._snapshot(card, answered)]
        if cmd.refusal is not None:
            return Refused(cmd.refusal)
        waiting = sum(entry.source != "server" for entry in self._state.queue)
        # No one waits in an idle conversation (rule 6); a paused queue's first
        # user turn starts in this append and no longer waits.
        if self._state.paused:
            waiting -= 1
        if waiting >= self._settings.queued_turns_max:
            return Refused("turn_queue_full")
        limit = self._settings.active_turns_max_per_caller
        if limit is not None and self._active_turns(cmd.caller_id) >= limit:
            return Refused("rate_limited")
        row = TurnRow(
            turn_id=self._ids(),
            info=info,
            status="queued",
            caller_id=cmd.caller_id,
            meaning_hash=cmd.meaning_hash,
            text=cmd.text,
            args=cmd.args,
            page_context=cmd.page_context,
        )
        if self._state.run is None and not self._state.paused:
            self._write([*self._begin(row), *answer])
            self._take_lease()
        else:
            paused = self._state.paused
            resume = self._start_queue(self._state.queue, paused=True) if paused else []
            self._turns[row.turn_id] = row
            queued = TurnQueuedValue(turn_id=row.turn_id, info=info, text=cmd.text)
            self._write([*resume, self._custom(TURN_QUEUED, queued), *answer])
            if resume:
                self._take_lease()
        self._last_active = self._ts
        return Accepted(row.turn_id, self._turns[row.turn_id].status)

    def _active_turns(self, caller_id: str) -> int:
        # The store counted before recovery ended these.
        ended = sum(
            row.caller_id == caller_id and row.status in _ENDED
            for row in self._turns.values()
        )
        return self._view.active_turns - ended

    def emit(self, cmd: Emit) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        events: list[ChatEvent] = []
        minted: list[str] = []
        message = self._state.message
        open_cards = dict(self._state.open_cards)
        cards = dict(self._view.cards)

        def mint() -> str:
            minted.append(self._ids())
            return minted[-1]

        def open_message() -> str:
            if message is None:
                raise LogViolationError("message_not_open")
            return message

        for op in cmd.ops:
            match op:
                case MessageStart():
                    message = mint()
                    events.append(
                        TextMessageStart(
                            timestamp=self._ts, message_id=message, role="assistant"
                        )
                    )
                case Delta():
                    events.append(
                        TextMessageContent(
                            timestamp=self._ts,
                            message_id=open_message(),
                            delta=op.text,
                        )
                    )
                case MessageEnd():
                    events.append(
                        TextMessageEnd(timestamp=self._ts, message_id=open_message())
                    )
                case ToolStart():
                    events.append(
                        ToolCallStart(
                            timestamp=self._ts,
                            tool_call_id=mint(),
                            tool_call_name=op.label,
                            parent_message_id=(
                                open_message() if op.in_message else None
                            ),
                        )
                    )
                case ToolEnd():
                    events += [
                        ToolCallEnd(timestamp=self._ts, tool_call_id=op.tool_call_id),
                        ToolCallResult(
                            timestamp=self._ts,
                            message_id=self._ids(),
                            tool_call_id=op.tool_call_id,
                            content="",
                        ),
                    ]
                case CardOpen():
                    # The open card of the kind expires first (rule 20).
                    old = cards.get(open_cards.get(op.kind, ""))
                    if old is not None:
                        expired = ExpiredCard(
                            actions=old.opened.actions, data=old.opened.data
                        )
                        events.append(self._snapshot(old, expired))
                    content = OpenCard(actions=list(op.actions), data=op.data)
                    card = CardRow(mint(), op.kind, "open", content)
                    # It must leave room for the card's final snapshot (rules 20, 21).
                    if not _fits(self._snapshot(card, _longest_answer(content))):
                        raise LogViolationError("card_size")
                    cards[card.card_id] = card
                    open_cards[op.kind] = card.card_id
                    events.append(self._snapshot(card, content))
                case AppEvent():
                    # Built first, so the model's own error is raised.
                    event = Custom(timestamp=self._ts, name=op.name, value=op.value)
                    if compact_size(event.value) > APP_VALUE_MAX_BYTES:
                        raise LogViolationError("custom_size")
                    events.append(event)
        self._write(events, "app")
        self._take_lease()
        return Emitted(tuple(minted))

    def steer(self, cmd: Steer) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        # The turns' messages cannot open inside the handler's (rule 14).
        if self._state.message is not None:
            raise LogViolationError("steered")
        events: list[ChatEvent] = []
        taken: list[SteeredTurn] = []
        for entry in self._state.queue:
            if entry.source != "text":
                break
            joining, joined = self._take(self._turn(entry.turn_id))
            events += joining
            taken.append(joined)
        self._write(events)
        self._take_lease()
        return Steered(tuple(taken))

    def finish(self, cmd: Finish) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        self._end_run(
            [self._run_finished(cmd.turn_id, "success")], "succeeded", stop=False
        )
        return Done()

    def fail(self, cmd: Fail) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        self._end_run([self._failure(cmd.error)], "failed", stop=False)
        return Done()

    def _failure(self, error: AppError | None) -> RunError:
        # An app never uses the library's codes (§9.3).
        if error is not None and error.code not in RUN_ERRORS:
            meta = (
                None
                if error.retryable is None
                else RunErrorMeta(tack_kit=RunErrorInfo(retryable=error.retryable))
            )
            try:
                failure = RunError(
                    timestamp=self._ts,
                    code=error.code,
                    message=error.message,
                    metadata=meta,
                )
            except ValidationError:
                failure = None
            if failure is not None and _fits(failure):
                return failure
        return self._library_error("turn_failed")

    def renew(self, cmd: Renew) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        self._take_lease()
        return Done()

    def cancel(self, cmd: Cancel) -> Outcome:
        # Decided before recovery, which comes after (rules 11, 12).
        row = self._view.turns.get(cmd.turn_id)
        # A held server run has no record, so the log knows no such turn.
        if row is None or (row.info.source == "server" and row.status == "queued"):
            self._recover()
            return Refused("turn_not_found")
        if row.status in _ENDED:
            self._recover()
            return Cancelled(row.status)
        source = row.info.source
        if source == "server" or (source == "card" and row.status == "queued"):
            self._recover()
            return Refused("turn_not_cancellable")
        if row.status == "queued":
            dequeued = TurnDequeuedValue(turn_id=row.turn_id, reason="cancelled")
            self._end_turn(row.turn_id, "cancelled")
            self._own_run([self._custom(TURN_DEQUEUED, dequeued)], {row.turn_id})
            self._recover()
            return Cancelled("cancelled")
        run = self._state.run
        # A running turn is the open run or steered into it.
        assert run is not None
        assert row.turn_id in (run.turn_id, *run.steered)
        # A steered turn is cancelled by cancelling the run it joined.
        if row.turn_id in run.steered and run.source == "server":
            self._recover()
            return Refused("turn_not_cancellable")
        self._end_run(
            [self._run_finished(run.turn_id, "cancelled")], "cancelled", pause=True
        )
        return Cancelled("cancelled")

    def send_now(self, cmd: SendNow) -> Outcome:
        # Decided before recovery, like a cancel (§7.5, rule 11).
        row = self._view.turns.get(cmd.turn_id)
        # A held server run has no record, so the log knows no such turn.
        if row is None or (row.info.source == "server" and row.status == "queued"):
            self._recover()
            return Refused("turn_not_found")
        if row.status != "queued":
            # The answer is the status after recovery.
            self._recover()
            return SentNow(self._turn(row.turn_id).status)
        queue = self._state.queue
        at = next(n for n, e in enumerate(queue) if e.turn_id == row.turn_id)
        users = [e for e in queue[: at + 1] if e.source != "server"]
        if any(e.source != "text" for e in users):
            # Only text turns at the head of the queue go out together (§7.5).
            self._recover()
            return Refused("turn_not_sendable")
        run = self._state.run
        if run is None:
            # A paused queue: the sent turns start at once, with no notice (rule 6).
            assert self._state.paused
            names = {e.turn_id for e in users}
            marked = tuple(
                replace(e, sent=True) if e.turn_id in names else e for e in queue
            )
            self._state = self._before = replace(self._state, queue=marked)
            self._write(self._start_queue(marked, paused=True))
            self._take_lease()
            return SentNow(self._turn(row.turn_id).status)
        # The handler stops at a held server run, so none may sit among them (§5.2).
        steers = cmd.steers and all(e.source == "text" for e in queue[: at + 1])
        if not queue[at].sent:
            notice = TurnSentNowValue(turn_id=row.turn_id)
            self._write([self._custom(TURN_SENT_NOW, notice)])
            if not steers and run.source != "server":
                self._end_run(
                    [self._run_finished(run.turn_id, "cancelled")], "cancelled"
                )
        # A repeated request writes nothing and never cancels a run.
        if steers:
            self._urge = run.turn_id
        self._recover()
        if self._state.run is None or self._state.run.turn_id != self._urge:
            # Recovery ended the run whose handler was to be asked.
            self._urge = None
        return SentNow(self._turn(row.turn_id).status)

    def archive(self) -> Outcome:
        # A second archive writes nothing (rule 13).
        if self._state.archived:
            return Done()
        notice = Custom(timestamp=self._ts, name=CONVERSATION_ARCHIVED, value={})
        run = self._state.run
        dequeues: list[ChatEvent] = []
        for entry in self._state.queue:
            if entry.source == "server":
                # A held run has no record, so nothing may name it (rule 8).
                self._forget.append(entry.turn_id)
                continue
            self._end_turn(entry.turn_id, "cancelled")
            dequeued = TurnDequeuedValue(turn_id=entry.turn_id, reason="archived")
            dequeues.append(self._custom(TURN_DEQUEUED, dequeued))
        if run is None:
            # Waiting turns are a paused queue's (rule 13).
            self._own_run([*dequeues, notice], {e.turn_id for e in self._state.queue})
            return Done()
        self._end_run(
            [notice, self._run_finished(run.turn_id, "cancelled")],
            "cancelled",
            first=dequeues,
            advance=False,
        )
        return Done()

    def recover(self) -> Outcome:
        self._recover()
        return Done()

    def _held_server_run(self, job: str, key: str | None) -> TurnRow | None:
        # A run that has started is never merged into (§5.1 rule 8).
        if key is None:
            return None
        for entry in self._state.queue:
            if entry.source != "server":
                continue
            row = self._turn(entry.turn_id)
            if (row.job, row.key) == (job, key):
                return row
        return None

    def start_server_run(self, cmd: StartServerRun) -> Outcome:
        max_seconds = cmd.max_seconds
        if max_seconds is None:
            max_seconds = self._settings.turn_seconds_default
        self._within_longest(max_seconds)
        self._recover()
        if self._state.archived:
            return Refused("conversation_archived")
        info: RunInfo = ServerSource(max_seconds=max_seconds)
        joined = self._held_server_run(cmd.job, cmd.key)
        if joined is not None:
            # A held run has no record, so only its row changes (rule 8).
            self._turns[joined.turn_id] = replace(joined, info=info, args=cmd.args)
            return Accepted(joined.turn_id, "queued", created=False)
        held = sum(entry.source == "server" for entry in self._state.queue)
        if held >= self._settings.server_runs_max:
            return Refused("server_runs_full")
        row = TurnRow(
            self._ids(), info, "queued", args=cmd.args, job=cmd.job, key=cmd.key
        )
        if self._state.run is None and not self._state.paused:
            self._write(self._begin(row))
            self._take_lease()
        else:
            # A held run waits without a record, also behind a paused queue (rule 8).
            self._turns[row.turn_id] = row
            entry = QueueEntry(row.turn_id, "server")
            self._state = replace(self._state, queue=(*self._state.queue, entry))
        return Accepted(row.turn_id, self._turns[row.turn_id].status)

    def withdraw_server_run(self, cmd: WithdrawServerRun) -> Outcome:
        # Decided before recovery, so the withdrawn run never starts (§5.3 rule 11).
        held = self._held_server_run(cmd.job, cmd.key)
        if held is not None:
            # Nothing to append: a held run has no record (§5.1 rule 8).
            queue = tuple(e for e in self._state.queue if e.turn_id != held.turn_id)
            self._state = replace(self._state, queue=queue)
            # Recovery starts the next run that is still held.
            self._before = self._state
            self._forget.append(held.turn_id)
        self._recover()
        return Done() if held is None else Cancelled("cancelled")


def step(
    view: View,
    now_ms: int,
    cmd: Command,
    ids: Callable[[], str],
    settings: Settings,
) -> Plan:
    """Decide what a command writes, as one append.

    Due recovery is written first (§5.3 rule 11), except for a cancel of a live
    turn, a send now, an archive and a withdrawal. A refused or fenced command may
    still carry recovery's records.

    Raises:
        LogViolationError: If the command would write what the contract forbids.
        ValueError: If a run's duration is above `turn_max_seconds` or the one
            its request names.
        pydantic.ValidationError: If an `Emit` value breaks a wire model.
    """
    work = _Step(view, now_ms, ids, settings)
    match cmd:
        case Accept():
            result = work.accept(cmd)
        case Emit():
            result = work.emit(cmd)
        case Steer():
            result = work.steer(cmd)
        case Finish():
            result = work.finish(cmd)
        case Fail():
            result = work.fail(cmd)
        case Renew():
            result = work.renew(cmd)
        case Cancel():
            result = work.cancel(cmd)
        case SendNow():
            result = work.send_now(cmd)
        case Archive():
            result = work.archive()
        case Recover():
            result = work.recover()
        case StartServerRun():
            result = work.start_server_run(cmd)
        case WithdrawServerRun():
            result = work.withdraw_server_run(cmd)
    return work.plan(result)
