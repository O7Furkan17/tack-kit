"""Record the golden fixtures in `contract/fixtures/` from the wire models.

Run `python -m tack_kit.contract.fixtures` to write them, or add `--check` to
fail when a committed fixture is out of date.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import JsonValue

from tack_kit.contract.cards import (
    AnsweredCard,
    CardAction,
    CardContent,
    ExpiredCard,
    OpenCard,
)
from tack_kit.contract.custom import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    ConversationArchivedValue,
    TurnDequeuedValue,
    TurnQueuedValue,
    TurnSentNowValue,
)
from tack_kit.contract.events import (
    ActivitySnapshot,
    ChatEvent,
    Custom,
    EventRecord,
    RunError,
    RunErrorInfo,
    RunErrorMeta,
    RunFinished,
    RunOutcome,
    RunStarted,
    RunStartedMeta,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
    ToolCallEnd,
    ToolCallResult,
    ToolCallStart,
)
from tack_kit.contract.http_fixtures import (
    HTTP,
    HTTP_SUFFIX,
    describe_http,
    render_http,
)
from tack_kit.contract.reader_fixtures import (
    CLEAN_STARTS,
    TIMELINE_SUFFIX,
    TIMELINES,
    TOLERANCE,
    TOLERANCE_SUFFIX,
    describe_tolerance,
    render_timeline,
    render_tolerance,
)
from tack_kit.contract.runs import (
    CardSource,
    IntentSource,
    RunInfo,
    ServerSource,
    TextSource,
)
from tack_kit.contract.stream_fixtures import STREAM_SUFFIX, STREAMS, render_stream
from tack_kit.contract.wire import TURN_TEXT_MAX_CHARS

DEFAULT_DIR: Final = Path(__file__).resolve().parents[4] / "contract" / "fixtures"
"""Where the fixtures live in a repository checkout."""

VALID_SUFFIX: Final = ".records.jsonl"
"""The file suffix of a valid fixture: one `EventRecord` per line."""

INVALID_SUFFIX: Final = ".json"
"""The file suffix of an invalid fixture."""

_CONVERSATION: Final = "c1"
_EPOCH: Final = 1_764_000_000_000
_APPEND_INTERVAL_MS: Final = 100
# The default turnDefaultSeconds (CONTRACT.md §2.7).
_RUN_SECONDS: Final = 600
_RUN_MS: Final = _RUN_SECONDS * 1000

# `_Log.append` stamps the events.
_UNSTAMPED: Final = 0


class _Log:
    def __init__(self) -> None:
        self.records: list[EventRecord] = []
        self._clock = _EPOCH

    def advance(self, ms: int) -> None:
        """Move the clock forward without appending, as time passes on a server."""
        self._clock += ms

    def append(self, *events: ChatEvent) -> None:
        # One reading stamps an append (CONTRACT.md §2.4); each append is later, so
        # tests can tell them apart.
        self._clock += _APPEND_INTERVAL_MS
        for event in events:
            stamped = event.model_copy(update={"timestamp": self._clock})
            self.records.append(EventRecord(seq=len(self.records) + 1, event=stamped))


def _run_started(turn_id: str, info: RunInfo) -> RunStarted:
    return RunStarted(
        timestamp=_UNSTAMPED,
        thread_id=_CONVERSATION,
        run_id=turn_id,
        metadata=RunStartedMeta(tack_kit=info),
    )


def _run_finished(
    turn_id: str, outcome: Literal["success", "cancelled"] = "success"
) -> RunFinished:
    return RunFinished(
        timestamp=_UNSTAMPED,
        thread_id=_CONVERSATION,
        run_id=turn_id,
        outcome=RunOutcome(type=outcome),
    )


def _run_error(code: str, message: str) -> RunError:
    return RunError(
        timestamp=_UNSTAMPED,
        code=code,
        message=message,
        metadata=RunErrorMeta(tack_kit=RunErrorInfo(retryable=True)),
    )


def _start(message_id: str) -> TextMessageStart:
    return TextMessageStart(
        timestamp=_UNSTAMPED, message_id=message_id, role="assistant"
    )


def _delta(message_id: str, delta: str) -> TextMessageContent:
    return TextMessageContent(timestamp=_UNSTAMPED, message_id=message_id, delta=delta)


def _end(message_id: str) -> TextMessageEnd:
    return TextMessageEnd(timestamp=_UNSTAMPED, message_id=message_id)


def _user_text(message_id: str, text: str) -> tuple[ChatEvent, ...]:
    return (
        TextMessageStart(timestamp=_UNSTAMPED, message_id=message_id, role="user"),
        _delta(message_id, text),
        _end(message_id),
    )


def _text_turn(
    turn_id: str,
    client_turn_id: str,
    message_id: str,
    text: str,
    *,
    seconds: int = _RUN_SECONDS,
) -> tuple[ChatEvent, ...]:
    info = TextSource(client_turn_id=client_turn_id, max_seconds=seconds)
    return (_run_started(turn_id, info), *_user_text(message_id, text))


def _reply(log: _Log, message_id: str, *deltas: str) -> None:
    log.append(_start(message_id))
    for delta in deltas:
        log.append(_delta(message_id, delta))
    log.append(_end(message_id))


def _tool_start(
    tool_call_id: str, label: str, parent_message_id: str | None = None
) -> ToolCallStart:
    return ToolCallStart(
        timestamp=_UNSTAMPED,
        tool_call_id=tool_call_id,
        tool_call_name=label,
        parent_message_id=parent_message_id,
    )


def _tool_end(tool_call_id: str, result_id: str) -> tuple[ChatEvent, ...]:
    # The result directly follows the end.
    return (
        ToolCallEnd(timestamp=_UNSTAMPED, tool_call_id=tool_call_id),
        ToolCallResult(
            timestamp=_UNSTAMPED,
            message_id=result_id,
            tool_call_id=tool_call_id,
            content="",
        ),
    )


def _card(card_id: str, kind: str, content: CardContent) -> ActivitySnapshot:
    return ActivitySnapshot(
        timestamp=_UNSTAMPED, message_id=card_id, activity_type=kind, content=content
    )


def _custom(name: str, value: JsonValue) -> Custom:
    return Custom(timestamp=_UNSTAMPED, name=name, value=value)


def _queued(turn_id: str, info: RunInfo, text: str | None = None) -> Custom:
    value = TurnQueuedValue(turn_id=turn_id, info=info, text=text)
    return _custom(TURN_QUEUED, value.model_dump(mode="json"))


def _dequeued(turn_id: str, reason: Literal["cancelled", "archived"]) -> Custom:
    value = TurnDequeuedValue(turn_id=turn_id, reason=reason)
    return _custom(TURN_DEQUEUED, value.model_dump(mode="json"))


def _steered(turn_id: str, message_id: str) -> Custom:
    value = TurnDequeuedValue(turn_id=turn_id, reason="steered", message_id=message_id)
    return _custom(TURN_DEQUEUED, value.model_dump(mode="json"))


def _sent_now(turn_id: str) -> Custom:
    return _custom(TURN_SENT_NOW, TurnSentNowValue(turn_id=turn_id).model_dump())


def _archived() -> Custom:
    return _custom(CONVERSATION_ARCHIVED, ConversationArchivedValue().model_dump())


_SAVE_KIND: Final = "confirm"
_SAVE_ACTIONS: Final = (
    CardAction(id="no", label="Not now", role="dismiss"),
    CardAction(id="yes", label="Save summary", role="primary"),
)
_SAVE_DATA: Final[dict[str, JsonValue]] = {"title": "Save the summary?"}


def _save_open() -> OpenCard:
    return OpenCard(actions=list(_SAVE_ACTIONS), data=_SAVE_DATA)


def _save_answered(action: str, summary: str | None) -> AnsweredCard:
    return AnsweredCard(
        actions=list(_SAVE_ACTIONS), data=_SAVE_DATA, action=action, summary=summary
    )


def _summarize_with_card(log: _Log) -> None:
    # Takes t1, k1, u1, a1 and card1.
    log.append(*_text_turn("t1", "k1", "u1", "Summarize this page."))
    _reply(log, "a1", "The page has three sections: setup, usage and upgrades.")
    log.append(_card("card1", _SAVE_KIND, _save_open()))
    log.append(_run_finished("t1"))


_SUMMARIZE: Final = IntentSource(
    max_seconds=_RUN_SECONDS,
    client_turn_id="k2",
    intent="summarize_page",
    label="Summarize this page",
)


@dataclass(frozen=True)
class _Valid:
    description: str
    build: Callable[[_Log], None]


_VALID: dict[str, _Valid] = {}


def _valid(name: str, description: str) -> Callable[[Callable[[_Log], None]], None]:
    def register(build: Callable[[_Log], None]) -> None:
        _VALID[name] = _Valid(description, build)

    return register


@_valid(
    "text-turn",
    "A typed turn: the user message, an assistant reply streamed in several "
    "deltas, and RUN_FINISHED with outcome success.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "What does this page cover?"))
    _reply(log, "a1", "It covers ", "installation, ", "configuration and upgrades.")
    log.append(_run_finished("t1"))


@_valid(
    "tool-call-overlap",
    "Two tool calls overlap each other and an assistant message; one names the "
    "message as its parent, the other overlaps it without a parentMessageId. "
    'Each closes with TOOL_CALL_END, then TOOL_CALL_RESULT with content "" in '
    "the same append.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Compare the two plans."))
    log.append(_start("a1"))
    log.append(_tool_start("x1", "Reading the pricing page…", parent_message_id="a1"))
    log.append(_tool_start("x2", "Searching the help center…"))
    log.append(_delta("a1", "Both plans include support. "))
    log.append(*_tool_end("x1", "r1"))
    log.append(_delta("a1", "The basic plan has fewer seats"))
    log.append(*_tool_end("x2", "r2"))
    log.append(_delta("a1", " and no single sign-on."))
    log.append(_end("a1"))
    log.append(_run_finished("t1"))


@_valid(
    "tool-without-label",
    "The handler called two tools, but only the one with a status label appears: "
    "a tool without a label emits nothing.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "When was this page last changed?"))
    log.append(_tool_start("x1", "Checking the page history…"))
    log.append(*_tool_end("x1", "r1"))
    # The second tool call has no label, so it writes no record.
    _reply(log, "a1", "It was last changed on 3 March.")
    log.append(_run_finished("t1"))


@_valid(
    "intent-chip",
    "Two intent turns, one with a capability label and one without. The chip "
    "takes the position of each RUN_STARTED.",
)
def _(log: _Log) -> None:
    log.append(
        _run_started(
            "t1",
            IntentSource(
                max_seconds=_RUN_SECONDS,
                client_turn_id="k1",
                intent="summarize_page",
                label="Summarize this page",
            ),
        )
    )
    log.append(_tool_start("x1", "Reading the page…"))
    log.append(*_tool_end("x1", "r1"))
    _reply(log, "a1", "The page has three sections.")
    log.append(_run_finished("t1"))
    log.append(
        _run_started(
            "t2",
            IntentSource(
                max_seconds=_RUN_SECONDS, client_turn_id="k2", intent="refresh_context"
            ),
        )
    )
    _reply(log, "a2", "Done. I read the page again.")
    log.append(_run_finished("t2"))


@_valid(
    "card-open-answered",
    "A card opens in one run and is answered while no run is open: the answered "
    "snapshot is the input of the answer's own run, and its summary is drawn.",
)
def _(log: _Log) -> None:
    _summarize_with_card(log)
    log.append(
        _run_started(
            "t2",
            CardSource(
                max_seconds=_RUN_SECONDS,
                client_turn_id="k2",
                card_id="card1",
                action="yes",
            ),
        ),
        _card("card1", _SAVE_KIND, _save_answered("yes", "Summary saved.")),
    )
    _reply(log, "a2", "Saved. You can find it under Notes.")
    log.append(_run_finished("t2"))


@_valid(
    "card-dismiss-hidden",
    "A card answered with its dismiss action. The summary is still on the wire, "
    "but the card's view is hidden.",
)
def _(log: _Log) -> None:
    _summarize_with_card(log)
    log.append(
        _run_started(
            "t2",
            CardSource(
                max_seconds=_RUN_SECONDS,
                client_turn_id="k2",
                card_id="card1",
                action="no",
            ),
        ),
        _card("card1", _SAVE_KIND, _save_answered("no", "Not saved.")),
    )
    _reply(log, "a2", "All right, I did not save it.")
    log.append(_run_finished("t2"))


@_valid(
    "card-answered-no-summary",
    "A card answered with its danger action and no summary; the card's view is hidden.",
)
def _(log: _Log) -> None:
    actions = [
        CardAction(id="keep", label="Keep it", role="dismiss"),
        CardAction(id="delete", label="Delete note", role="danger"),
    ]
    data: dict[str, JsonValue] = {"note": "Meeting notes, 3 March"}
    log.append(*_text_turn("t1", "k1", "u1", "Delete my old meeting note."))
    _reply(log, "a1", "Please confirm.")
    log.append(_card("card1", "confirm_delete", OpenCard(actions=actions, data=data)))
    log.append(_run_finished("t1"))
    answered = AnsweredCard(actions=actions, data=data, action="delete")
    log.append(
        _run_started(
            "t2",
            CardSource(
                max_seconds=_RUN_SECONDS,
                client_turn_id="k2",
                card_id="card1",
                action="delete",
            ),
        ),
        _card("card1", "confirm_delete", answered),
    )
    _reply(log, "a2", "The note is deleted.")
    log.append(_run_finished("t2"))


@_valid(
    "card-expired-by-newer",
    "A new card of the same kind expires the open one: the expired snapshot and "
    "the new open snapshot are one append, and only the new card is answered.",
)
def _(log: _Log) -> None:
    kind = "reply_draft"
    actions = [
        CardAction(id="discard", label="Discard", role="dismiss"),
        CardAction(id="edit", label="Edit", role="secondary"),
        CardAction(id="send", label="Send", role="primary"),
    ]
    first: dict[str, JsonValue] = {"draft": "Thanks for the update. I will review it."}
    second: dict[str, JsonValue] = {"draft": "Thanks, will review."}
    log.append(*_text_turn("t1", "k1", "u1", "Draft a reply to this thread."))
    _reply(log, "a1", "Here is a draft.")
    log.append(_card("card1", kind, OpenCard(actions=actions, data=first)))
    log.append(_run_finished("t1"))
    log.append(*_text_turn("t2", "k2", "u2", "Make it shorter."))
    _reply(log, "a2", "Here is a shorter draft.")
    log.append(
        _card("card1", kind, ExpiredCard(actions=actions, data=first)),
        _card("card2", kind, OpenCard(actions=actions, data=second)),
    )
    log.append(_run_finished("t2"))
    answered = AnsweredCard(
        actions=actions, data=second, action="send", summary="Reply sent."
    )
    log.append(
        _run_started(
            "t3",
            CardSource(
                max_seconds=_RUN_SECONDS,
                client_turn_id="k3",
                card_id="card2",
                action="send",
            ),
        ),
        _card("card2", kind, answered),
    )
    _reply(log, "a3", "Sent.")
    log.append(_run_finished("t3"))


@_valid(
    "card-answer-during-open-message",
    "A card answer is accepted while an assistant message is open: turn_queued "
    "and the answered snapshot land between TEXT_MESSAGE_START and END, the one "
    "place CUSTOM events are otherwise not allowed.",
)
def _(log: _Log) -> None:
    _summarize_with_card(log)
    answer = CardSource(
        max_seconds=_RUN_SECONDS, client_turn_id="k3", card_id="card1", action="yes"
    )
    log.append(*_text_turn("t2", "k2", "u2", "Also list the open questions."))
    log.append(_start("a2"))
    log.append(_delta("a2", "The open questions are "))
    log.append(
        _queued("t3", answer),
        _card("card1", _SAVE_KIND, _save_answered("yes", "Summary saved.")),
    )
    log.append(_delta("a2", "pricing and support hours."))
    log.append(_end("a2"))
    log.append(_run_finished("t2"), _run_started("t3", answer))
    _reply(log, "a3", "I saved the summary.")
    log.append(_run_finished("t3"))


@_valid(
    "card-during-tool-call",
    "A card opens while a tool call is open and no text message is. Rule 22 "
    "limits only what lands inside a text message, so the open snapshot is "
    "valid here.",
)
def _(log: _Log) -> None:
    actions = [
        CardAction(id="keep", label="Keep it", role="dismiss"),
        CardAction(id="delete", label="Delete note", role="danger"),
    ]
    data: dict[str, JsonValue] = {"note": "Meeting notes, 3 March"}
    log.append(*_text_turn("t1", "k1", "u1", "Delete my old meeting note."))
    log.append(_tool_start("x1", "Finding the note…"))
    log.append(_card("card1", "confirm_delete", OpenCard(actions=actions, data=data)))
    log.append(*_tool_end("x1", "r1"))
    _reply(log, "a1", "Please confirm.")
    log.append(_run_finished("t1"))


@_valid(
    "queued-two-text-turns-fifo",
    "Two typed turns are queued with their text while a run is open. Each starts "
    "in the same append as the terminal event of the run before it, first in, "
    "first out.",
)
def _(log: _Log) -> None:
    second = "Also check the second page."
    third = "Then compare them."
    log.append(*_text_turn("t1", "k1", "u1", "Check the first page."))
    log.append(_tool_start("x1", "Reading the first page…"))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), second)
    )
    log.append(
        _queued("t3", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"), third)
    )
    log.append(*_tool_end("x1", "r1"))
    _reply(log, "a1", "The first page lists five steps.")
    log.append(_run_finished("t1"), *_text_turn("t2", "k2", "u2", second))
    _reply(log, "a2", "The second page lists three steps.")
    log.append(_run_finished("t2"), *_text_turn("t3", "k3", "u3", third))
    _reply(log, "a3", "The second page leaves out the setup steps.")
    log.append(_run_finished("t3"))


@_valid(
    "queued-then-dequeued",
    "A queued typed turn is cancelled before it starts: turn_dequeued with "
    "reason cancelled, and the turn never gets a RUN_STARTED.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Translate this page into French."))
    log.append(_start("a1"))
    log.append(_delta("a1", "Voici la traduction. "))
    log.append(
        _queued(
            "t2",
            TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"),
            "Actually, make it German.",
        )
    )
    log.append(_delta("a1", "La page explique l'installation."))
    log.append(_dequeued("t2", "cancelled"))
    log.append(_end("a1"))
    log.append(_run_finished("t1"))


@_valid(
    "cancel-mid-message",
    "A running turn is cancelled with an assistant message and a tool call "
    "open. One append closes both and writes RUN_FINISHED with outcome "
    "cancelled; the queued turn waits in a paused queue. The next turn the "
    "user sends starts it, and the new turn queues behind it.",
)
def _(log: _Log) -> None:
    follow_up = "Stop, just give me the title."
    then = "Then the first heading."
    text = TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2")
    log.append(*_text_turn("t1", "k1", "u1", "Write a long summary of this page."))
    log.append(_start("a1"))
    log.append(_tool_start("x1", "Reading the page…", parent_message_id="a1"))
    log.append(_delta("a1", "The page starts with "))
    log.append(_queued("t2", text, follow_up))
    log.append(*_tool_end("x1", "r1"), _end("a1"), _run_finished("t1", "cancelled"))
    log.append(
        *_text_turn("t2", "k2", "u2", follow_up),
        _queued("t3", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"), then),
    )
    _reply(log, "a2", "The title is “Getting started”.")
    log.append(_run_finished("t2"), *_text_turn("t3", "k3", "u3", then))
    _reply(log, "a3", "The first heading is “Install”.")
    log.append(_run_finished("t3"))


@_valid(
    "paused-queue-remove-and-send-now",
    "Three turns wait when the running turn is cancelled, so the queue is "
    "paused. Removing the last one writes its turn_dequeued in a server run of "
    "its own. A send now of the second starts the first at once, with the "
    "second joining its run and no turn_sent_now.",
)
def _(log: _Log) -> None:
    def text(key: str) -> TextSource:
        return TextSource(max_seconds=_RUN_SECONDS, client_turn_id=key)

    log.append(*_text_turn("t1", "k1", "u1", "Summarize this page."))
    log.append(_start("a1"))
    log.append(_delta("a1", "This page "))
    log.append(_queued("t2", text("k2"), "Shorter, please."))
    log.append(_queued("t3", text("k3"), "And in French."))
    log.append(_queued("t4", text("k4"), "Add a title."))
    log.append(_end("a1"), _run_finished("t1", "cancelled"))
    log.append(
        _run_started("s1", ServerSource(max_seconds=_RUN_SECONDS)),
        _dequeued("t4", "cancelled"),
        _run_finished("s1"),
    )
    log.append(
        *_text_turn("t2", "k2", "u2", "Shorter, please."),
        _steered("t3", "u3"),
        *_user_text("u3", "And in French."),
    )
    _reply(log, "a2", "Une page courte.")
    log.append(_run_finished("t2"))


@_valid(
    "archive-while-paused",
    "The running turn is cancelled while a turn waits, so the queue is paused. "
    "An archive then dequeues the waiting turn inside a server run of its own.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Summarize this page."))
    log.append(_start("a1"))
    log.append(
        _queued(
            "t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), "Thanks."
        )
    )
    log.append(_end("a1"), _run_finished("t1", "cancelled"))
    log.append(
        _run_started("s1", ServerSource(max_seconds=_RUN_SECONDS)),
        _dequeued("t2", "archived"),
        _archived(),
        _run_finished("s1"),
    )


@_valid(
    "archive-while-busy",
    "Archive while a turn runs with open items and two turns wait, one of them "
    "a card answer. One append dequeues both, closes the open items, writes "
    "conversation_archived and ends the run as cancelled.",
)
def _(log: _Log) -> None:
    _summarize_with_card(log)
    log.append(*_text_turn("t2", "k2", "u2", "Now list the action items."))
    log.append(_start("a2"))
    log.append(_delta("a2", "The action items are "))
    log.append(_tool_start("x1", "Searching the page…"))
    log.append(
        _queued(
            "t3",
            TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"),
            "And who owns them?",
        )
    )
    log.append(
        _queued(
            "t4",
            CardSource(
                max_seconds=_RUN_SECONDS,
                client_turn_id="k4",
                card_id="card1",
                action="yes",
            ),
        ),
        _card("card1", _SAVE_KIND, _save_answered("yes", "Summary saved.")),
    )
    log.append(
        _dequeued("t3", "archived"),
        _dequeued("t4", "archived"),
        *_tool_end("x1", "r1"),
        _end("a2"),
        _archived(),
        _run_finished("t2", "cancelled"),
    )


@_valid(
    "archive-while-idle",
    "Archive while no run is open: a server run written whole in one append "
    "holds the conversation_archived notice, and its RUN_FINISHED ends the log.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Hello!"))
    _reply(log, "a1", "Hello! How can I help?")
    log.append(_run_finished("t1"))
    log.append(
        _run_started("t2", ServerSource(max_seconds=_RUN_SECONDS)),
        _archived(),
        _run_finished("t2"),
    )


@_valid(
    "run-error-turn-lost",
    "The worker dies mid-reply. Recovery writes, in one append, the closing "
    "records, RUN_ERROR turn_lost marked retryable, and the RUN_STARTED of the "
    "queued intent turn. Read with a 200 ms lease and times in ms after the "
    "log's first clock reading, 1764000000000: RUN_STARTED at 100 takes the "
    "lease until 300, the handler's appends renew it to 500, the acceptance at "
    "400 is not recovery, and recovery at 500 finds it expired, long before "
    "the deadline at 600100, its maxSeconds after RUN_STARTED.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Explain the setup steps."))
    log.append(_start("a1"))
    log.append(_delta("a1", "First, install "))
    log.append(_queued("t2", _SUMMARIZE))
    log.append(
        _end("a1"),
        _run_error("turn_lost", "The reply stopped unexpectedly. Please try again."),
        _run_started("t2", _SUMMARIZE),
    )
    _reply(log, "a2", "The page has three sections.")
    log.append(_run_finished("t2"))


@_valid(
    "turn-timeout",
    "A turn runs past its maxSeconds (600 s, the default) with two tool calls "
    "open: one append closes them in the order they started, then RUN_ERROR "
    "turn_timeout ends the run. The handler keeps its lease with heartbeats, "
    "so the deadline passes first.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Find every mention of pricing."))
    log.append(_tool_start("x1", "Searching the site…"))
    log.append(_tool_start("x2", "Searching the help center…"))
    log.advance(_RUN_MS)
    log.append(
        *_tool_end("x1", "r1"),
        *_tool_end("x2", "r2"),
        _run_error("turn_timeout", "This took too long. Please try again."),
    )


@_valid(
    "turn-durations",
    "Each run has its own duration. A text turn given 5 s ends with RUN_ERROR "
    "turn_timeout more than 5 s after its RUN_STARTED, while its 30 s lease "
    "has not expired. An intent turn given 7 200 s answers an hour later and "
    "ends with RUN_FINISHED: longer than the 600 s default, within its own "
    "duration.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Is the status page up?", seconds=5))
    log.advance(5_000)
    log.append(_run_error("turn_timeout", "This took too long. Please try again."))
    search = IntentSource(
        client_turn_id="k2",
        intent="deep_search",
        label="Search in depth",
        max_seconds=7_200,
    )
    log.append(_run_started("t2", search))
    log.advance(3_600_000)
    _reply(log, "a1", "I found three reports on the outage.")
    log.append(_run_finished("t2"))


@_valid(
    "timeout-starts-queued",
    "A turn with a queued turn behind it runs past its maxSeconds: one append "
    "closes its message, writes RUN_ERROR turn_timeout and starts the queued "
    "turn with its input records. The handler keeps its lease with "
    "heartbeats, so the deadline passes first.",
)
def _(log: _Log) -> None:
    follow_up = "Only the first page, please."
    log.append(*_text_turn("t1", "k1", "u1", "Check every page for broken links."))
    log.append(_start("a1"))
    log.append(_delta("a1", "Checking "))
    log.append(
        _queued(
            "t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), follow_up
        )
    )
    log.advance(_RUN_MS)
    log.append(
        _end("a1"),
        _run_error("turn_timeout", "This took too long. Please try again."),
        *_text_turn("t2", "k2", "u2", follow_up),
    )
    _reply(log, "a2", "The first page has no broken links.")
    log.append(_run_finished("t2"))


@_valid(
    "turn-failed",
    "The handler fails mid-reply: one append closes the partial message and "
    "writes RUN_ERROR turn_failed, marked retryable.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Summarize this page."))
    log.append(_start("a1"))
    log.append(_delta("a1", "The page "))
    log.append(
        _end("a1"),
        _run_error("turn_failed", "Something went wrong. Please try again."),
    )


@_valid(
    "cancel-queued-during-recovery",
    "A queued turn is cancelled while the open run's lease has expired. The "
    "cancel's dequeue comes first, then recovery's closing records, RUN_ERROR "
    "turn_lost and the next queued RUN_STARTED, all in one append, so the "
    "cancelled turn never starts. Read with a 250 ms lease and times in ms "
    "after the log's first clock reading, 1764000000000: the handler's "
    "append at 300 renews the lease to 550, so the acceptances at 400 and "
    "500 find it alive and are not recovery, and the cancel at 600 finds it "
    "expired.",
)
def _(log: _Log) -> None:
    refresh = IntentSource(
        max_seconds=_RUN_SECONDS, client_turn_id="k3", intent="refresh_context"
    )
    log.append(*_text_turn("t1", "k1", "u1", "Summarize the release notes."))
    log.append(_start("a1"))
    log.append(_delta("a1", "The release "))
    log.append(
        _queued(
            "t2",
            TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"),
            "Skip the fixes.",
        )
    )
    log.append(_queued("t3", refresh))
    log.append(
        _dequeued("t2", "cancelled"),
        _end("a1"),
        _run_error("turn_lost", "The reply stopped unexpectedly. Please try again."),
        _run_started("t3", refresh),
    )
    _reply(log, "a3", "Done. I read the page again.")
    log.append(_run_finished("t3"))


@_valid(
    "server-run-custom",
    "A server-initiated run waits behind a user turn without any record, starts "
    "in the same append as that turn's RUN_FINISHED, and carries an app CUSTOM "
    "event.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "What changed since yesterday?"))
    log.append(_start("a1"))
    log.append(_delta("a1", "Two pages changed. I am preparing a report."))
    log.append(_end("a1"))
    log.append(
        _run_finished("t1"), _run_started("t2", ServerSource(max_seconds=_RUN_SECONDS))
    )
    log.append(
        _custom("acme.report_ready", {"reportId": "rep_17", "pages": 3, "note": None})
    )
    log.append(_run_finished("t2"))


@_valid(
    "server-run-held-behind-user-turns",
    "A server run requested between two queued user turns starts after the "
    "first and before the second. It has no record while it waits, so the log "
    "cannot show when it was requested: its place in the queue is checked by "
    "review and by the server's tests, not by the walker.",
)
def _(log: _Log) -> None:
    second = "And list the authors."
    refresh = IntentSource(
        max_seconds=_RUN_SECONDS, client_turn_id="k3", intent="refresh_context"
    )
    log.append(*_text_turn("t1", "k1", "u1", "Summarize the changes."))
    log.append(_start("a1"))
    log.append(_delta("a1", "Three pages changed."))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), second)
    )
    # Server run s1 is requested here, between the acceptances.
    log.append(_queued("t3", refresh))
    log.append(_end("a1"))
    log.append(_run_finished("t1"), *_text_turn("t2", "k2", "u2", second))
    _reply(log, "a2", "Ana and Ben wrote them.")
    log.append(
        _run_finished("t2"), _run_started("s1", ServerSource(max_seconds=_RUN_SECONDS))
    )
    log.append(_custom("acme.digest_ready", {"digestId": "dg_4"}))
    log.append(_run_finished("s1"), _run_started("t3", refresh))
    _reply(log, "a3", "Done. I read the page again.")
    log.append(_run_finished("t3"))


@_valid(
    "archive-running-server-run",
    "Archive while a server run is open and a user turn waits inside it: the "
    "archive dequeues the turn and ends the server run as cancelled.",
)
def _(log: _Log) -> None:
    log.append(*_text_turn("t1", "k1", "u1", "Any news?"))
    _reply(log, "a1", "Not yet. I will check the feeds.")
    log.append(
        _run_finished("t1"), _run_started("s1", ServerSource(max_seconds=_RUN_SECONDS))
    )
    log.append(_custom("acme.sync_started", {"feeds": 2}))
    log.append(
        _queued(
            "t2",
            TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"),
            "Show me the news.",
        )
    )
    log.append(
        _dequeued("t2", "archived"),
        _archived(),
        _run_finished("s1", "cancelled"),
    )


@_valid(
    "steer-mid-run",
    "A running turn takes two queued text turns after its tool call ends and "
    "before its reply. One append holds, for each, turn_dequeued with reason "
    "steered and the messageId of its user message, then that message. It "
    "stops at the queued intent turn, which starts after the run, in its "
    "order. The steered turns end with the run that took them.",
)
def _(log: _Log) -> None:
    bullets, short = "Use bullet points.", "And keep it short."
    refresh = IntentSource(
        max_seconds=_RUN_SECONDS, client_turn_id="k4", intent="refresh_context"
    )
    log.append(*_text_turn("t1", "k1", "u1", "Draft the release note."))
    log.append(_tool_start("x1", "Reading the changes"))
    log.append(
        _queued(
            "t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), bullets
        )
    )
    log.append(
        _queued("t3", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"), short)
    )
    log.append(_queued("t4", refresh))
    log.append(*_tool_end("x1", "r1"))
    log.append(
        _steered("t2", "u2"),
        *_user_text("u2", bullets),
        _steered("t3", "u3"),
        *_user_text("u3", short),
    )
    _reply(log, "a1", "- Three fixes.\n- One new setting.")
    log.append(_run_finished("t1"), _run_started("t4", refresh))
    _reply(log, "a2", "Done. I read the page again.")
    log.append(_run_finished("t4"))


@_valid(
    "steer-into-server-run",
    "A server run takes a text turn queued while it runs and goes on with it. "
    "The steered turn ends with the server run.",
)
def _(log: _Log) -> None:
    ask = "Only the security fixes, please."
    log.append(*_text_turn("t1", "k1", "u1", "Send me the weekly digest."))
    _reply(log, "a1", "I will write it in a moment.")
    log.append(
        _run_finished("t1"), _run_started("s1", ServerSource(max_seconds=_RUN_SECONDS))
    )
    log.append(_custom("acme.digest_started", {"week": 49}))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), ask)
    )
    log.append(_steered("t2", "u2"), *_user_text("u2", ask))
    _reply(log, "a2", "Two security fixes shipped this week.")
    log.append(_run_finished("s1"))


@_valid(
    "steered-run-cancelled",
    "A turn steered into a user turn's run is cancelled with it: a cancel of "
    "either turn ends the run that holds both. One append closes the open "
    "message and writes RUN_FINISHED with outcome cancelled, and both turns "
    "read cancelled.",
)
def _(log: _Log) -> None:
    ask = "Compare it with last year."
    log.append(*_text_turn("t1", "k1", "u1", "Summarize the budget."))
    log.append(_start("a1"))
    log.append(_delta("a1", "The budget grew "))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), ask)
    )
    log.append(_delta("a1", "by four percent."))
    log.append(_end("a1"))
    log.append(_steered("t2", "u2"), *_user_text("u2", ask))
    log.append(_start("a2"))
    log.append(_delta("a2", "Last year it "))
    log.append(_end("a2"), _run_finished("t1", "cancelled"))


@_valid(
    "send-now-ahead-of-server-run",
    "A turn is sent now while the running turn does not steer: one append "
    "records the send now, ends the running turn as cancelled and starts the "
    "sent turn, ahead of a server "
    "run the server requested before it. The held run has no record, so its "
    "place in the queue is not visible in this log; the server's tests check "
    "it.",
)
def _(log: _Log) -> None:
    ask = "Stop, just give me the total."
    log.append(*_text_turn("t1", "k1", "u1", "List every invoice of March."))
    log.append(_start("a1"))
    log.append(_delta("a1", "Invoice 1: "))
    # Server run s1 is requested here; it waits without a record.
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), ask)
    )
    # The client sends t2 now.
    log.append(
        _sent_now("t2"),
        _end("a1"),
        _run_finished("t1", "cancelled"),
        *_text_turn("t2", "k2", "u2", ask),
    )
    _reply(log, "a2", "The total is 4 120 EUR.")
    log.append(
        _run_finished("t2"), _run_started("s1", ServerSource(max_seconds=_RUN_SECONDS))
    )
    log.append(_custom("acme.invoices_synced", {"count": 12}))
    log.append(_run_finished("s1"))


@_valid(
    "send-now-sends-the-queue-together",
    "The last of two queued text turns is sent now while the running turn does "
    "not steer. One append records the send now, closes the running turn's "
    "message, ends that turn as cancelled, starts the first text turn and joins "
    "the second to its run. The user turns keep their order: the intent and the text "
    "turn behind the sent turns wait and start after them.",
)
def _(log: _Log) -> None:
    unpaid, total = "Also list the unpaid ones.", "And give me the total."
    later = "Then export them."
    refresh = IntentSource(
        max_seconds=_RUN_SECONDS, client_turn_id="k4", intent="refresh_context"
    )
    log.append(*_text_turn("t1", "k1", "u1", "Summarise the March invoices."))
    log.append(_start("a1"))
    log.append(_delta("a1", "March had 14 invoices. "))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), unpaid)
    )
    log.append(
        _queued("t3", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"), total)
    )
    log.append(_queued("t4", refresh))
    log.append(
        _queued("t5", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k5"), later)
    )
    # The client sends t3 now, and t2 ahead of it.
    log.append(
        _sent_now("t3"),
        _end("a1"),
        _run_finished("t1", "cancelled"),
        *_text_turn("t2", "k2", "u2", unpaid),
        _steered("t3", "u3"),
        *_user_text("u3", total),
    )
    _reply(log, "a2", "Two are unpaid: 7 and 12. The total is 4 120 EUR.")
    log.append(_run_finished("t2"), _run_started("t4", refresh))
    _reply(log, "a4", "Done. I read the page again.")
    log.append(_run_finished("t4"), *_text_turn("t5", "k5", "u5", later))
    _reply(log, "a5", "Exported to invoices-march.csv.")
    log.append(_run_finished("t5"))


@_valid(
    "send-now-into-a-steering-run",
    "The last of two queued text turns is sent now while the running turn's "
    "handler steers. The request records the send now and writes nothing else; "
    "the user turns keep their order. The handler closes its message, takes both text "
    "turns from the head of the queue and answers them in its run.",
)
def _(log: _Log) -> None:
    late, short = "Mention the late delivery.", "Keep it short."
    log.append(*_text_turn("t1", "k1", "u1", "Draft a reply to the supplier."))
    log.append(_start("a1"))
    log.append(_delta("a1", "Dear supplier, thank you for "))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), late)
    )
    log.append(
        _queued("t3", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"), short)
    )
    # The handler is asked to take the sent turns.
    log.append(_sent_now("t3"))
    log.append(_end("a1"))
    log.append(
        _steered("t2", "u2"),
        *_user_text("u2", late),
        _steered("t3", "u3"),
        *_user_text("u3", short),
    )
    _reply(log, "a2", "Dear supplier, the order arrived late. Please confirm.")
    log.append(_run_finished("t1"))


@_valid(
    "send-now-behind-a-server-run",
    "Three queued text turns are sent now while a server-initiated run that "
    "does not steer is open. The request records the send now and writes "
    "nothing else. The client then cancels the second turn, which is no longer "
    "sent. When the server run ends, the same append starts the first text turn "
    "and joins the third to its run.",
)
def _(log: _Log) -> None:
    which, when, why = "Which invoices changed?", "When?", "And why?"
    log.append(_run_started("s1", ServerSource(max_seconds=_RUN_SECONDS)))
    log.append(
        _queued("t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), which)
    )
    log.append(
        _queued("t3", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k3"), when)
    )
    log.append(
        _queued("t4", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k4"), why)
    )
    log.append(_sent_now("t4"))
    log.append(_dequeued("t3", "cancelled"))
    log.append(_custom("acme.invoices_synced", {"count": 12}))
    log.append(
        _run_finished("s1"),
        *_text_turn("t2", "k2", "u2", which),
        _steered("t4", "u4"),
        *_user_text("u4", why),
    )
    _reply(log, "a2", "Invoices 7 and 12 changed: both were paid.")
    log.append(_run_finished("t2"))


@dataclass(frozen=True)
class _Invalid:
    description: str
    rejected_by_schema: bool
    build: Callable[[], dict[str, Any]]


_INVALID: dict[str, _Invalid] = {}


def _invalid(
    name: str, description: str, *, rejected_by_schema: bool
) -> Callable[[Callable[[], dict[str, Any]]], None]:
    def register(build: Callable[[], dict[str, Any]]) -> None:
        _INVALID[name] = _Invalid(description, rejected_by_schema, build)

    return register


def _record(event: ChatEvent) -> dict[str, Any]:
    stamped = event.model_copy(update={"timestamp": _EPOCH})
    return EventRecord(seq=1, event=stamped).model_dump(mode="json")


def _open_card_record() -> dict[str, Any]:
    return _record(_card("card1", _SAVE_KIND, _save_open()))


@_invalid(
    "duplicate-action-ids",
    "Two actions of one card share an id.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _open_card_record()
    record["event"]["content"]["actions"][0]["id"] = "yes"
    return record


@_invalid(
    "two-dismiss-actions",
    "A card has two dismiss actions.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _open_card_record()
    record["event"]["content"]["actions"][1]["role"] = "dismiss"
    return record


@_invalid(
    "answered-action-not-listed",
    "An answered card names an action that is not one of its actions.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(_card("card1", _SAVE_KIND, _save_answered("yes", "Saved.")))
    record["event"]["content"]["action"] = "maybe"
    return record


@_invalid("no-actions", "A card has no actions.", rejected_by_schema=True)
def _() -> dict[str, Any]:
    record = _open_card_record()
    record["event"]["content"]["actions"] = []
    return record


@_invalid("nine-actions", "A card has nine actions.", rejected_by_schema=True)
def _() -> dict[str, Any]:
    record = _open_card_record()
    record["event"]["content"]["actions"] = [
        {"id": f"option_{n}", "label": f"Option {n}", "role": "secondary"}
        for n in range(1, 10)
    ]
    return record


@_invalid(
    "turn-queued-text-without-text-source",
    "tack-kit.turn_queued carries text for a turn whose source is not text.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(_queued("t2", _SUMMARIZE))
    record["event"]["value"]["text"] = "Summarize this page"
    return record


@_invalid(
    "turn-queued-text-missing",
    "tack-kit.turn_queued leaves out the text of a typed turn.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(
        _queued(
            "t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), "Hello"
        )
    )
    del record["event"]["value"]["text"]
    return record


@_invalid(
    "turn-queued-text-whitespace",
    "tack-kit.turn_queued carries typed text that is only whitespace.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(
        _queued(
            "t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), "Hello"
        )
    )
    record["event"]["value"]["text"] = " \u00a0\t"
    return record


@_invalid(
    "turn-queued-text-too-long",
    "tack-kit.turn_queued carries typed text longer than a turn allows.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(
        _queued(
            "t2", TextSource(max_seconds=_RUN_SECONDS, client_turn_id="k2"), "Hello"
        )
    )
    record["event"]["value"]["text"] = "a" * (TURN_TEXT_MAX_CHARS + 1)
    return record


@_invalid(
    "turn-queued-server-source",
    "tack-kit.turn_queued announces a server-initiated turn.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(_queued("t2", _SUMMARIZE))
    record["event"]["value"]["info"] = {"source": "server"}
    return record


@_invalid(
    "turn-dequeued-steered-without-message",
    "tack-kit.turn_dequeued with reason steered leaves out the messageId of the "
    "user message.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(_steered("t2", "u2"))
    del record["event"]["value"]["messageId"]
    return record


@_invalid(
    "turn-dequeued-message-without-steered",
    "tack-kit.turn_dequeued names a messageId for a turn that was not steered.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(_dequeued("t2", "cancelled"))
    record["event"]["value"]["messageId"] = "u2"
    return record


@_invalid(
    "turn-sent-now-without-turn",
    "tack-kit.turn_sent_now leaves out the turnId of the last turn sent now.",
    rejected_by_schema=False,
)
def _() -> dict[str, Any]:
    record = _record(_sent_now("t3"))
    del record["event"]["value"]["turnId"]
    return record


@_invalid(
    "snake-case-key",
    "An event uses the Python field name message_id instead of the wire name "
    "messageId.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_end("a1"))
    event = record["event"]
    event["message_id"] = event.pop("messageId")
    return record


@_invalid(
    "snake-case-metadata-key",
    "RUN_STARTED metadata uses the Python field name tack_kit instead of the "
    "wire key tack-kit.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_run_started("t1", ServerSource(max_seconds=_RUN_SECONDS)))
    metadata = record["event"]["metadata"]
    metadata["tack_kit"] = metadata.pop("tack-kit")
    return record


@_invalid(
    "null-optional-field",
    "An optional field is sent as null instead of being left out.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_tool_start("x1", "Reading the page…"))
    record["event"]["parentMessageId"] = None
    return record


@_invalid(
    "extra-key",
    "An event carries a field the contract does not define.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_delta("a1", "Hello"))
    record["event"]["turnId"] = "t1"
    return record


@_invalid("missing-type", "An event has no type.", rejected_by_schema=True)
def _() -> dict[str, Any]:
    record = _record(_end("a1"))
    del record["event"]["type"]
    return record


@_invalid(
    "float-timestamp",
    "An event timestamp is not an integer.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_end("a1"))
    record["event"]["timestamp"] = _EPOCH + 0.5
    return record


@_invalid(
    "reserved-card-kind",
    "A card kind uses the reserved tack-kit. prefix.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _open_card_record()
    record["event"]["activityType"] = "tack-kit.confirm"
    return record


@_invalid(
    "unknown-library-custom",
    "A CUSTOM name uses the reserved tack-kit. prefix but is not one this "
    "version defines.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_archived())
    record["event"]["name"] = "tack-kit.conversation_restored"
    return record


@_invalid(
    "unsafe-integer-in-value",
    "An app CUSTOM value holds a whole number above 2^53 - 1.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_custom("acme.report_ready", {"reportId": "rep_17", "pages": 3}))
    record["event"]["value"]["pages"] = 2**53
    return record


@_invalid(
    "id-trailing-newline",
    "A messageId ends with a line feed, which a pattern anchored with $ must "
    "not let through.",
    rejected_by_schema=True,
)
def _() -> dict[str, Any]:
    record = _record(_end("a1"))
    record["event"]["messageId"] = "a1\n"
    return record


def _valid_log(name: str) -> list[EventRecord]:
    log = _Log()
    _VALID[name].build(log)
    return log.records


def _render_valid(name: str) -> str:
    return "".join(record.model_dump_json() + "\n" for record in _valid_log(name))


def _render_invalid(invalid: _Invalid) -> str:
    body = {
        "description": invalid.description,
        "rejectedBySchema": invalid.rejected_by_schema,
        "record": invalid.build(),
    }
    return json.dumps(body, indent=2, ensure_ascii=False) + "\n"


def _render_readme() -> str:
    lines = [
        "# Golden fixtures",
        "",
        "Generated by `python -m tack_kit.contract.fixtures` from the models in",
        "`python/src/tack_kit/contract/`. Do not edit these files by hand: change",
        "the recorder and run `pnpm contract:generate`. The rules they pin down are",
        "in [CONTRACT.md](../CONTRACT.md).",
        "",
        "## valid/",
        "",
        f"Each `<name>{VALID_SUFFIX}` file is one conversation's event log: one",
        "`EventRecord` per line, in `seq` order, starting at `seq` 1. Every record",
        "validates against `contract.schema.json`, and every event against the",
        "vendored AG-UI schema. The Python tests also walk each log as one AG-UI",
        "stream and check the ordering rules of CONTRACT.md §5. Records written in",
        "one append share a timestamp (§2.4), and each append is stamped later",
        "than the one before. The server's clamp allows equal timestamps, but",
        "these fixtures never use them, so the tests can tell appends apart. The",
        "logs assume the default limits of §2.7. A log whose recovery depends on",
        "the lease TTL, which is not a limit, names the TTL in its description.",
        "",
        "What a scenario shows beyond those rules, such as a card answer that",
        "carries a summary, is checked only by reviewing the fixture's diff.",
        "",
        f"Each log has a `<name>{TIMELINE_SUFFIX}` file next to it. It holds the",
        "timeline (CONTRACT.md §5.9) a reader must hold after chosen records of",
        "the log, as `checkpoints` of `{afterSeq, timeline}`. The last checkpoint",
        "is the end of the log. These expectations are written by hand in",
        "`reader_fixtures.py`, so a reader is checked against them, not against",
        "its own earlier output. `cleanStarts` lists the `seq` of every clean",
        "start of the log (CONTRACT.md §7.6), also read off by hand: a reader",
        "that starts at one with an empty timeline and joins the earlier piece",
        "must hold the same timeline as a reader of the whole log.",
        "",
        "| Fixture | Scenario |",
        "| --- | --- |",
        *(f"| `{name}` | {valid.description} |" for name, valid in _VALID.items()),
        "",
        "## invalid/",
        "",
        f"Each `<name>{INVALID_SUFFIX}` file holds one `record` the models reject.",
        "`rejectedBySchema` tells whether `contract.schema.json` rejects it too.",
        "When it is false, the record breaks a rule the schema does not carry",
        "(CONTRACT.md §6.2, §4.2) and is otherwise valid, so only the models'",
        "validators catch it.",
        "",
        "| Fixture | Broken rule |",
        "| --- | --- |",
        *(
            f"| `{name}` | {invalid.description} |"
            for name, invalid in _INVALID.items()
        ),
        "",
        "## tolerance/",
        "",
        f"Each `<name>{TOLERANCE_SUFFIX}` file holds raw `steps` that a reader",
        "receives in order, some of them broken. Each step gives the `record`, the",
        "`result` a reader reaches (`applied`, `skipped`, `duplicate`, `gap`,",
        "`invalid` or `unknown`), whether it reports `invalid_event`",
        "(`reported`) and whether the app's event callback receives the event",
        "(`app`). `timeline` is what the reader holds after the last step.",
        "The rules are CONTRACT.md §2.6, §5.7 and §8.6.",
        "",
        "| Fixture | Rules shown |",
        "| --- | --- |",
        *(
            f"| `{name}` | {description} |"
            for name, description in describe_tolerance()
        ),
        "",
        "## stream/",
        "",
        f"Each `<name>{STREAM_SUFFIX}` file holds the text of an SSE response as",
        "`chunks`, cut where a network might cut it, and the `frames` a reader",
        "finds in it, in order. A frame gives its `data`, its `id` when the frame",
        "has one (an `id:` line that contains NUL is ignored), and",
        "`seq`: the `seq` of the record, or `null` when the frame is a protocol",
        "error. Frames a reader ignores are not listed. The expected frames are",
        "written by hand in `stream_fixtures.py`. The rules are CONTRACT.md §8.3.",
        "",
        "| Fixture | Rules shown |",
        "| --- | --- |",
        *(f"| `{name}` | {stream.description} |" for name, stream in STREAMS.items()),
        "",
        "## http/",
        "",
        f"Each `<name>{HTTP_SUFFIX}` file describes a server (`settings` and the",
        "fake `app` it runs), the conversations it holds before the first step",
        "(`seed`), the ids it mints (`ids`) and `steps`: clock moves, what the",
        "handlers dispatched from then on do, and exchanges. An exchange is a",
        "`request`, the `response` the server must give and the appends it",
        "committed (`appended`), each a list of records. A request carries its",
        "body as JSON (`body`), as text (`bodyText`) or as bytes (`bodyBase64`).",
        "A stream response's `bodyText` holds frames only; a server's stream",
        "matches it once its optional `retry:` line and its comment lines are",
        "removed. The ids a server mints are compared up to a renaming, in the",
        "order they first appear, and a `RUN_ERROR` message matches any safe",
        "text. The format is CONTRACT.md §10; the expected responses and records",
        "are written by hand in `http_fixtures.py`.",
        "",
        "No server replays them yet. Until one does, the Python tests check each",
        "file on its own: bodies and records against the models, error codes",
        "against §9.2, `Allow` and preflight headers against §7.0 and §7.10,",
        "the seeded and appended records with the walker of the `valid/` logs,",
        "and the stamps, statuses, recovery causes and due recovery, the",
        "conversations current and each list page hold, page sizes, intent",
        "labels, ids and settings against the rules they follow. `appended`",
        "lists each append on its own, so the walker sees where appends split.",
        "Which check answers a request that breaks several, as",
        "`errors-precedence` shows, is checked only by reviewing the fixture's",
        "diff.",
        "",
        "| Fixture | Rules shown |",
        "| --- | --- |",
        *(
            f"| `{name}` | {description} |"
            for name, description in describe_http(_valid_log)
        ),
    ]
    return "\n".join(lines) + "\n"


def render_fixtures() -> dict[str, str]:
    """Render every fixture file, keyed by its path in the fixtures directory."""
    if TIMELINES.keys() != _VALID.keys():
        raise ValueError("every valid log needs its expected timelines, and only those")
    files = {"README.md": _render_readme()}
    for name in _VALID:
        files[f"valid/{name}{VALID_SUFFIX}"] = _render_valid(name)
        files[f"valid/{name}{TIMELINE_SUFFIX}"] = render_timeline(
            TIMELINES[name], CLEAN_STARTS[name]
        )
    for name, build in TOLERANCE.items():
        files[f"tolerance/{name}{TOLERANCE_SUFFIX}"] = render_tolerance(build)
    for name, invalid in _INVALID.items():
        files[f"invalid/{name}{INVALID_SUFFIX}"] = _render_invalid(invalid)
    for name, stream in STREAMS.items():
        files[f"stream/{name}{STREAM_SUFFIX}"] = render_stream(stream)
    for name, build in HTTP.items():
        files[f"http/{name}{HTTP_SUFFIX}"] = render_http(build, _valid_log)
    return files


def _recorded_files(directory: Path) -> set[str]:
    # A file the recorder does not own is never reported or deleted.
    owned = [
        ("valid", f"*{VALID_SUFFIX}"),
        ("valid", f"*{TIMELINE_SUFFIX}"),
        ("invalid", f"*{INVALID_SUFFIX}"),
        ("tolerance", f"*{TOLERANCE_SUFFIX}"),
        ("stream", f"*{STREAM_SUFFIX}"),
        ("http", f"*{HTTP_SUFFIX}"),
    ]
    found = {
        path.relative_to(directory).as_posix()
        for folder, pattern in owned
        for path in (directory / folder).glob(pattern)
    }
    if (directory / "README.md").exists():
        found.add("README.md")
    return found


def main(argv: Sequence[str] | None = None) -> int:
    """Write the fixtures, or with `--check` return 1 when one is out of date."""
    parser = argparse.ArgumentParser(
        prog="python -m tack_kit.contract.fixtures",
        description="Record the tack-kit contract's golden fixtures.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_DIR,
        help="fixtures directory to write or check (default: %(default)s)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit with status 1 if any fixture differs from the models",
    )
    args = parser.parse_args(argv)
    directory: Path = args.output
    rendered = render_fixtures()
    extra = sorted(_recorded_files(directory) - rendered.keys())
    if args.check:
        stale = [
            path
            for path, content in rendered.items()
            if not (directory / path).exists()
            or (directory / path).read_text(encoding="utf-8") != content
        ]
        for path in [*stale, *extra]:
            print(
                f"{directory / path} is out of date; "
                "run python -m tack_kit.contract.fixtures",
                file=sys.stderr,
            )
        return 1 if stale or extra else 0
    for path, content in rendered.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    for path in extra:
        (directory / path).unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
