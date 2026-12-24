import json
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from contract_schema import CONTRACT_DIR, schema_validator
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from tack_kit.contract import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    ActivitySnapshot,
    AnsweredCard,
    CardSource,
    Custom,
    EventRecord,
    ExpiredCard,
    OpenCard,
    RunError,
    RunFinished,
    RunInfo,
    RunStarted,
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
)
from tack_kit.contract.fixtures import INVALID_SUFFIX, VALID_SUFFIX

FIXTURES_DIR = CONTRACT_DIR / "fixtures"
VALID_FILES = sorted((FIXTURES_DIR / "valid").glob(f"*{VALID_SUFFIX}"))
INVALID_FILES = sorted((FIXTURES_DIR / "invalid").glob(f"*{INVALID_SUFFIX}"))


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def by_name(paths: list[Path]) -> list[Any]:
    return [pytest.param(path, id=path.name) for path in paths]


def fixture_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


AG_UI_EVENT: Validator = Draft202012Validator(
    _load(CONTRACT_DIR / "vendor/ag-ui/schema.json")
)

CONTRACT_RECORD = schema_validator("EventRecord")


@pytest.mark.parametrize("path", by_name(VALID_FILES))
def test_valid_fixture_round_trips_byte_for_byte(path: Path) -> None:
    lines = fixture_lines(path)
    records = [EventRecord.model_validate_json(line) for line in lines]

    assert [record.model_dump_json() for record in records] == lines
    assert [record.seq for record in records] == list(range(1, len(lines) + 1))


@pytest.mark.parametrize("path", by_name(VALID_FILES))
def test_valid_fixture_events_are_ag_ui_events(path: Path) -> None:
    for line in fixture_lines(path):
        AG_UI_EVENT.validate(json.loads(line)["event"])


@pytest.mark.parametrize("path", by_name(VALID_FILES))
def test_valid_fixture_records_match_the_contract_schema(path: Path) -> None:
    for line in fixture_lines(path):
        CONTRACT_RECORD.validate(json.loads(line))


@pytest.mark.parametrize("path", by_name(VALID_FILES))
def test_valid_fixture_is_one_well_ordered_stream(path: Path) -> None:
    records = [EventRecord.model_validate_json(line) for line in fixture_lines(path)]

    check_stream(records)


_Log = list[dict[str, Any]]


def _swap_dequeues(log: _Log) -> None:
    log[19]["event"], log[20]["event"] = log[20]["event"], log[19]["event"]


def _dequeue_in_own_append(log: _Log) -> None:
    log[19]["event"]["timestamp"] -= 50


def _dequeue_cancelled(log: _Log) -> None:
    log[19]["event"]["value"]["reason"] = "cancelled"


def _close_before_dequeue(log: _Log) -> None:
    events = [record["event"] for record in log[19:23]]
    for record, event in zip(log[19:23], events[2:] + events[:2], strict=True):
        record["event"] = event


def _finish_with(outcome: str) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        log[-1]["event"]["outcome"]["type"] = outcome

    return edit


# Each breaks one rule-13 check in a valid archive log.
BROKEN_ARCHIVES = {
    "dequeue-out-of-order": (
        "archive-while-busy",
        _swap_dequeues,
        "archive dequeues out of queue order",
    ),
    "dequeue-in-its-own-append": (
        "archive-while-busy",
        _dequeue_in_own_append,
        "an archived dequeue without conversation_archived in its append",
    ),
    "dequeue-for-another-reason": (
        "archive-while-busy",
        _dequeue_cancelled,
        "the archive append dequeues a turn for another reason",
    ),
    "close-before-dequeue": (
        "archive-while-busy",
        _close_before_dequeue,
        "the archive append closes an item before it dequeues a turn",
    ),
    "busy-archive-succeeds": (
        "archive-while-busy",
        _finish_with("success"),
        "an idle archive succeeds and a busy archive is cancelled",
    ),
    "idle-archive-cancelled": (
        "archive-while-idle",
        _finish_with("cancelled"),
        "an idle archive succeeds and a busy archive is cancelled",
    ),
}


@pytest.mark.parametrize("case", BROKEN_ARCHIVES)
def test_stream_check_refuses_a_broken_archive(case: str) -> None:
    name, edit, message = BROKEN_ARCHIVES[case]
    log = [
        json.loads(line)
        for line in fixture_lines(FIXTURES_DIR / "valid" / f"{name}{VALID_SUFFIX}")
    ]
    edit(log)
    records = [EventRecord.model_validate_json(json.dumps(record)) for record in log]

    with pytest.raises(pytest.fail.Exception, match=re.escape(message)):
        check_stream(records)


def _parent(seq: int, parent: str) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        log[seq - 1]["event"]["parentMessageId"] = parent

    return edit


def _shift(seqs: range, ms: int) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        for seq in seqs:
            log[seq - 1]["event"]["timestamp"] += ms

    return edit


def _stamp(seqs: range, timestamp: int) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        for seq in seqs:
            log[seq - 1]["event"]["timestamp"] = timestamp

    return edit


def reorder(seqs: range, order: list[int]) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        events = {seq: log[seq - 1]["event"] for seq in seqs}
        for seq, source in zip(seqs, order, strict=True):
            log[seq - 1]["event"] = events[source]

    return edit


def _chain(*edits: Callable[[_Log], None]) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        for step in edits:
            step(log)

    return edit


def _retryable(seq: int, value: bool | None) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        event = log[seq - 1]["event"]
        if value is None:
            del event["metadata"]
        else:
            event["metadata"]["tack-kit"]["retryable"] = value

    return edit


def _drop_label(seq: int) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        del log[seq - 1]["event"]["metadata"]["tack-kit"]["label"]

    return edit


def _replace(seq: int, event: dict[str, Any]) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        log[seq - 1]["event"] = {
            "timestamp": log[seq - 1]["event"]["timestamp"],
            **event,
        }

    return edit


def _notice(seq: int, **fields: Any) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        log[seq - 1]["event"]["value"].update(fields)

    return edit


def _queued_intent(seq: int) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        value = log[seq - 1]["event"]["value"]
        del value["text"]
        value["info"] = {**value["info"], "source": "intent", "intent": "refresh"}

    return edit


_RUN_STARTED_AT = 1_764_000_000_100
_STEERED_AT = 1_764_000_000_700

# Each breaks one walker rule in a valid log.
BROKEN_STREAMS = {
    "parent-is-a-user-message": (
        "tool-call-overlap",
        _parent(7, "u1"),
        "parentMessageId names no open assistant message",
    ),
    "parent-opens-after-the-call": (
        "intent-chip",
        _parent(2, "a1"),
        "parentMessageId names no open assistant message",
    ),
    "parent-unknown": (
        "tool-call-overlap",
        _parent(7, "a9"),
        "parentMessageId names no open assistant message",
    ),
    "result-in-its-own-append": (
        "tool-call-overlap",
        _shift(range(10, 11), 50),
        "TOOL_CALL_END and TOOL_CALL_RESULT are not one append",
    ),
    "message-closed-before-tool": (
        "cancel-mid-message",
        reorder(range(9, 12), [11, 9, 10]),
        "a tool call is closed after the message",
    ),
    "dequeue-after-recovery-closes": (
        "cancel-queued-during-recovery",
        reorder(range(9, 11), [10, 9]),
        "the terminal append closes an item before it dequeues a turn",
    ),
    "acceptance-before-recovery": (
        "run-error-turn-lost",
        _stamp(range(7, 8), _RUN_STARTED_AT + 400),
        "an acceptance comes before recovery in one append",
    ),
    "tools-closed-out-of-start-order": (
        "turn-timeout",
        reorder(range(7, 11), [9, 10, 7, 8]),
        "tool calls are closed out of their start order",
    ),
    "timeout-at-the-limit": (
        "turn-timeout",
        _stamp(range(7, 12), _RUN_STARTED_AT + 600_000),
        "turn_timeout within maxSeconds of RUN_STARTED",
    ),
    "timeout-too-early": (
        "turn-timeout",
        _stamp(range(7, 12), _RUN_STARTED_AT + 300),
        "turn_timeout within maxSeconds of RUN_STARTED",
    ),
    "run-info-differs-from-turn-queued": (
        "run-error-turn-lost",
        _drop_label(10),
        "RunInfo differs from turn_queued",
    ),
    "library-error-not-retryable": (
        "run-error-turn-lost",
        _retryable(9, False),
        "a library RUN_ERROR code is always retryable",
    ),
    "library-error-without-retryable": (
        "turn-failed",
        _retryable(8, None),
        "a library RUN_ERROR code is always retryable",
    ),
    "steered-out-of-queue-order": (
        "steer-mid-run",
        reorder(range(11, 19), [15, 16, 17, 18, 11, 12, 13, 14]),
        "a steered turn is the text turn at the head of the queue",
    ),
    "steered-turn-is-not-text": (
        "steer-mid-run",
        _queued_intent(6),
        "a steered turn is the text turn at the head of the queue",
    ),
    "steered-inside-a-message": (
        "steered-run-cancelled",
        _chain(
            reorder(range(9, 14), [10, 11, 12, 13, 9]),
            _stamp(range(9, 14), _STEERED_AT),
        ),
        "steered inside a message",
    ),
    "steered-message-is-another": (
        "steer-mid-run",
        _notice(11, messageId="u9"),
        "user text is only the input of a text turn",
    ),
    "steered-message-in-its-own-append": (
        "steer-mid-run",
        _shift(range(12, 19), 50),
        "a text turn's input is START, one CONTENT and END",
    ),
    "sent-now-of-a-running-turn": (
        "send-now-sends-the-queue-together",
        _notice(11, turnId="t1"),
        "a send now names a queued text turn with only text turns ahead",
    ),
    "sent-now-of-an-intent": (
        "send-now-sends-the-queue-together",
        _notice(11, turnId="t4"),
        "a send now names a queued text turn with only text turns ahead",
    ),
    "sent-now-behind-an-intent": (
        "send-now-sends-the-queue-together",
        _notice(11, turnId="t5"),
        "a send now names a queued text turn with only text turns ahead",
    ),
    "sent-now-twice": (
        "send-now-into-a-steering-run",
        _replace(
            10,
            {
                "type": "CUSTOM",
                "name": "tack-kit.turn_sent_now",
                "value": {"turnId": "t3"},
            },
        ),
        "a send now names a queued text turn with only text turns ahead",
    ),
    "sent-turns-start-behind-a-server-run": (
        "send-now-sends-the-queue-together",
        _replace(
            14,
            {
                "type": "RUN_STARTED",
                "threadId": "c1",
                "runId": "s9",
                "metadata": {"tack-kit": {"source": "server", "maxSeconds": 600}},
            },
        ),
        "the next run is the sent turns'",
    ),
    "sent-now-after-a-closing": (
        "send-now-sends-the-queue-together",
        reorder(range(11, 13), [12, 11]),
        "a send now is the first record of its append",
    ),
    "sent-now-inside-an-append": (
        "send-now-sends-the-queue-together",
        _stamp(range(11, 12), 1_764_000_000_700),
        "a send now is the first record of its append",
    ),
    "sent-turn-joins-late": (
        "send-now-sends-the-queue-together",
        _shift(range(18, 22), 50),
        "the sent turns join the run in the append that starts it",
    ),
    "steered-text-differs": (
        "steer-mid-run",
        _notice(7, text="And keep it long."),
        "the user message is not the queued text",
    ),
}


def broken_log(name: str, edit: Callable[[_Log], None]) -> list[EventRecord]:
    log = [
        json.loads(line)
        for line in fixture_lines(FIXTURES_DIR / "valid" / f"{name}{VALID_SUFFIX}")
    ]
    edit(log)
    return [EventRecord.model_validate_json(json.dumps(record)) for record in log]


@pytest.mark.parametrize("case", BROKEN_STREAMS)
def test_stream_check_refuses_a_broken_log(case: str) -> None:
    name, edit, message = BROKEN_STREAMS[case]
    records = broken_log(name, edit)

    with pytest.raises(pytest.fail.Exception, match=re.escape(message)):
        check_stream(records)


# Rule 17 orders only the items open before the append.
TERMINAL_APPENDS_WITH_WHOLE_ITEMS = {
    # None was open before the append.
    "tools-and-message-opened-in-the-append": (
        "tool-call-overlap",
        _chain(
            reorder(range(9, 16), [12, 13, 11, 14, 15, 9, 10]),
            _stamp(range(5, 17), _RUN_STARTED_AT + 100),
        ),
    ),
    # Only x1 was open before the append.
    "message-opened-in-the-append": (
        "intent-chip",
        _chain(
            reorder(range(3, 8), [5, 6, 7, 3, 4]),
            _stamp(range(3, 9), _RUN_STARTED_AT + 200),
        ),
    ),
    # Steering cancels nothing, so rule 11 does not order it.
    "steered-after-a-closing": (
        "steered-run-cancelled",
        _stamp(range(9, 18), _STEERED_AT + 300),
    ),
}


@pytest.mark.parametrize("case", TERMINAL_APPENDS_WITH_WHOLE_ITEMS)
def test_stream_check_orders_only_the_items_open_before_the_terminal_append(
    case: str,
) -> None:
    name, edit = TERMINAL_APPENDS_WITH_WHOLE_ITEMS[case]

    check_stream(broken_log(name, edit))


def test_stream_check_parts_appends_that_share_a_timestamp() -> None:
    # Two appends may share a timestamp (§2.4).
    records = broken_log("cancel-mid-message", reorder(range(9, 12), [11, 9, 10]))

    check_stream(records, append_starts={10})


@pytest.mark.parametrize("path", by_name(INVALID_FILES))
def test_invalid_fixture_is_rejected(path: Path) -> None:
    fixture = _load(path)
    record = fixture["record"]

    with pytest.raises(ValidationError):
        EventRecord.model_validate_json(json.dumps(record))
    # Checks the schema verdict in both directions.
    assert CONTRACT_RECORD.is_valid(record) is not fixture["rejectedBySchema"]


def test_spec_example_is_the_text_turn_fixture() -> None:
    spec = (CONTRACT_DIR / "CONTRACT.md").read_text(encoding="utf-8")
    examples = spec.split("\n## 13. Examples\n", 1)[1]
    block = re.search(r"```jsonl\n(.*?)```", examples, re.DOTALL)

    assert block is not None
    assert block[1] == (FIXTURES_DIR / f"valid/text-turn{VALID_SUFFIX}").read_text(
        encoding="utf-8"
    )


# Walks a log by CONTRACT.md §5. Fixtures stamp each append later than the last;
# a server may not (§2.4), so a caller can name the append starts.

_LIBRARY_ERRORS = frozenset({"turn_failed", "turn_lost", "turn_timeout"})


@dataclass
class _Card:
    kind: str
    state: str


@dataclass
class _Stream:
    records: list[EventRecord]
    append_starts: frozenset[int] = frozenset()
    thread_id: str | None = None
    open_run: str | None = None
    started: set[str] = field(default_factory=set[str])
    dequeued: set[str] = field(default_factory=set[str])
    queue: list[TurnQueuedValue] = field(default_factory=list[TurnQueuedValue])
    # CONTRACT.md §7.5.
    sent: list[str] = field(default_factory=list[str])
    # Rule 6: a cancel left user turns waiting.
    paused: bool = False
    open_message: TextMessageStart | None = None
    open_tools: set[str] = field(default_factory=set[str])
    tool_ids: set[str] = field(default_factory=set[str])
    # Rule 17.
    tool_starts: dict[str, int] = field(default_factory=dict[str, int])
    run_started_at: int | None = None
    # In ms (§4.1).
    run_max_ms: int = 0
    # Messages, tool results and cards share one id space (§2.3).
    message_ids: set[str] = field(default_factory=set[str])
    cards: dict[str, _Card] = field(default_factory=dict[str, _Card])

    def at(self, index: int) -> EventRecord | None:
        return self.records[index] if 0 <= index < len(self.records) else None


def _require(condition: bool, record: EventRecord, message: str) -> None:
    if not condition:
        pytest.fail(f"seq {record.seq}: {message}")


def _queued(event: Custom) -> TurnQueuedValue:
    return TurnQueuedValue.model_validate_json(json.dumps(event.value))


def _dequeued(event: Custom) -> TurnDequeuedValue:
    return TurnDequeuedValue.model_validate_json(json.dumps(event.value))


def _same_append(
    stream: _Stream, first: EventRecord, second: EventRecord | None
) -> bool:
    # CONTRACT.md §2.4.
    if second is None or second.event.timestamp != first.event.timestamp:
        return False
    low, high = sorted((first.seq, second.seq))
    return not any(low < seq <= high for seq in stream.append_starts)


def _start_of_append(stream: _Stream, index: int) -> list[EventRecord]:
    # The records of the append before `index`.
    start = index
    while start > 0 and _same_append(
        stream, stream.records[index], stream.records[start - 1]
    ):
        start -= 1
    return stream.records[start:index]


def _rest_of_append(stream: _Stream, index: int) -> list[EventRecord]:
    # The records of the append after `index`.
    end = index + 1
    while end < len(stream.records) and _same_append(
        stream, stream.records[index], stream.records[end]
    ):
        end += 1
    return stream.records[index + 1 : end]


def check_stream(
    records: list[EventRecord],
    append_starts: Collection[int] = (),
) -> None:
    stream = _Stream(records, append_starts=frozenset(append_starts))
    for index, record in enumerate(records):
        previous = stream.at(index - 1)
        if previous is not None:
            _require(
                record.event.timestamp >= previous.event.timestamp,
                record,
                "timestamp decreases",
            )
            if isinstance(previous.event, ToolCallEnd):
                # Rules 3 and 15.
                _require(
                    isinstance(record.event, ToolCallResult)
                    and record.event.tool_call_id == previous.event.tool_call_id,
                    record,
                    "TOOL_CALL_RESULT must follow TOOL_CALL_END",
                )
                _require(
                    _same_append(stream, previous, record),
                    record,
                    "TOOL_CALL_END and TOOL_CALL_RESULT are not one append",
                )
        if not isinstance(record.event, RunStarted):
            # Rule 4.
            _require(stream.open_run is not None, record, "event outside a run")
        _check_event(stream, index)
    assert stream.open_run is not None or not stream.queue or stream.paused, (
        "queued turns left"
    )


def _check_event(stream: _Stream, index: int) -> None:
    record = stream.records[index]
    event = record.event
    match event:
        case RunStarted():
            _check_run_started(stream, index, event)
        case RunFinished() | RunError():
            _check_terminal(stream, index, event)
        case TextMessageStart():
            # Rule 14.
            _require(stream.open_message is None, record, "messages overlap")
            _require(event.message_id not in stream.message_ids, record, "id reused")
            if event.role == "user":
                _check_user_text(stream, index)
            stream.message_ids.add(event.message_id)
            stream.open_message = event
        case TextMessageContent() | TextMessageEnd():
            open_id = stream.open_message and stream.open_message.message_id
            _require(open_id == event.message_id, record, "message is not open")
            if isinstance(event, TextMessageEnd):
                stream.open_message = None
        case ToolCallStart():
            _require(event.tool_call_id not in stream.tool_ids, record, "id reused")
            if event.parent_message_id is not None:
                # Rule 16.
                _require(
                    stream.open_message is not None
                    and stream.open_message.message_id == event.parent_message_id
                    and stream.open_message.role == "assistant",
                    record,
                    "parentMessageId names no open assistant message",
                )
            stream.tool_ids.add(event.tool_call_id)
            stream.open_tools.add(event.tool_call_id)
            stream.tool_starts[event.tool_call_id] = index
        case ToolCallEnd():
            _require(
                event.tool_call_id in stream.open_tools, record, "call is not open"
            )
            stream.open_tools.remove(event.tool_call_id)
        case ToolCallResult():
            # Rule 15.
            previous = stream.at(index - 1)
            _require(
                previous is not None
                and isinstance(previous.event, ToolCallEnd)
                and previous.event.tool_call_id == event.tool_call_id,
                record,
                "TOOL_CALL_RESULT without its TOOL_CALL_END",
            )
            _require(event.message_id not in stream.message_ids, record, "id reused")
            stream.message_ids.add(event.message_id)
        case ActivitySnapshot():
            _check_card(stream, index, event)
        case Custom():
            _check_custom(stream, index, event)


def _check_run_started(stream: _Stream, index: int, event: RunStarted) -> None:
    record = stream.records[index]
    info = event.metadata.tack_kit
    # Rule 5.
    _require(stream.open_run is None, record, "a run is already open")
    _require(
        event.run_id not in stream.started | stream.dequeued,
        record,
        f"turn {event.run_id} cannot start",
    )
    if stream.thread_id is None:
        stream.thread_id = event.thread_id
    _require(event.thread_id == stream.thread_id, record, "another thread")
    queued = [value.turn_id for value in stream.queue]
    head: TurnQueuedValue | None = None
    # CONTRACT.md §7.5.
    _require(
        not stream.sent or event.run_id == stream.sent[0],
        record,
        "the next run is the sent turns'",
    )
    if event.run_id in queued:
        # Rule 6.
        stream.paused = False
        head = stream.queue.pop(0)
        _require(head.turn_id == event.run_id, record, "queue order broken")
        _require(head.info == info, record, "RunInfo differs from turn_queued")
        joining = stream.sent[1:]
        stream.sent = []
        for n, turn_id in enumerate(joining):
            notice = stream.at(index + 4 + 4 * n)
            _require(
                notice is not None
                and _same_append(stream, record, notice)
                and _steered_turn(notice) == turn_id,
                record,
                "the sent turns join the run in the append that starts it",
            )
    else:
        # Rule 8.
        _require(
            info.source == "server" or not queued,
            record,
            "an unannounced user turn starts while turns are queued",
        )
        if isinstance(info, CardSource):
            # CONTRACT.md §5.2.
            following = stream.at(index + 1)
            _require(
                following is not None
                and _same_append(stream, record, following)
                and isinstance(following.event, ActivitySnapshot)
                and following.event.message_id == info.card_id
                and isinstance(following.event.content, AnsweredCard),
                record,
                "a card turn's input is its answered snapshot",
            )
    if isinstance(info, TextSource):
        _check_user_text(stream, index + 1, None if head is None else head.text)
    stream.started.add(event.run_id)
    stream.open_run = event.run_id
    stream.run_started_at = event.timestamp
    stream.run_max_ms = info.max_seconds * 1000


def _check_user_text(stream: _Stream, index: int, text: str | None = None) -> None:
    # CONTRACT.md §5.2.
    run_started = stream.records[index - 1]
    anchor = run_started.event
    first = stream.at(index)
    _require(
        (
            isinstance(anchor, RunStarted)
            and isinstance(anchor.metadata.tack_kit, TextSource)
        )
        or (
            first is not None
            and isinstance(first.event, TextMessageStart)
            and _steered_id(run_started) == first.event.message_id
        ),
        run_started,
        "user text is only the input of a text turn",
    )
    events = [
        record.event
        for record in stream.records[index : index + 3]
        if _same_append(stream, run_started, record)
    ]
    match events:
        case [
            TextMessageStart(role="user") as start,
            TextMessageContent() as content,
            TextMessageEnd() as end,
        ] if content.message_id == start.message_id == end.message_id:
            _require(
                text is None or content.delta == text,
                run_started,
                "the user message is not the queued text",
            )
        case _:
            pytest.fail(
                f"seq {run_started.seq}: a text turn's input is START, one "
                "CONTENT and END of a user message in the same append"
            )


def _is_dequeue(record: EventRecord) -> bool:
    return isinstance(record.event, Custom) and record.event.name == TURN_DEQUEUED


def _steered_turn(record: EventRecord) -> str | None:
    if _steered_id(record) is None:
        return None
    assert isinstance(record.event, Custom)
    return _dequeued(record.event).turn_id


def _steered_id(record: EventRecord) -> str | None:
    if not (isinstance(record.event, Custom) and record.event.name == TURN_DEQUEUED):
        return None
    value = _dequeued(record.event)
    return value.message_id if value.reason == "steered" else None


def _check_terminal(stream: _Stream, index: int, event: RunFinished | RunError) -> None:
    record = stream.records[index]
    if isinstance(event, RunFinished):
        _require(event.run_id == stream.open_run, record, "ends another run")
        _require(event.thread_id == stream.thread_id, record, "another thread")
    # Rule 17.
    _require(stream.open_message is None, record, "message left open")
    _require(not stream.open_tools, record, "tool call left open")
    # Rule 7.
    append = _start_of_append(stream, index)
    messages_opened = {
        earlier.event.message_id
        for earlier in append
        if isinstance(earlier.event, TextMessageStart)
    }
    tools_opened = {
        earlier.event.tool_call_id
        for earlier in append
        if isinstance(earlier.event, ToolCallStart)
    }
    closing = [
        earlier
        for earlier in append
        if not (
            isinstance(earlier.event, TextMessageEnd)
            and earlier.event.message_id in messages_opened
        )
        and not (
            isinstance(earlier.event, ToolCallEnd | ToolCallResult)
            and earlier.event.tool_call_id in tools_opened
        )
    ]
    ends = [
        stream.tool_starts[earlier.event.tool_call_id]
        for earlier in closing
        if isinstance(earlier.event, ToolCallEnd)
    ]
    _require(
        ends == sorted(ends), record, "tool calls are closed out of their start order"
    )
    message_end = next(
        (
            n
            for n, earlier in enumerate(closing)
            if isinstance(earlier.event, TextMessageEnd)
        ),
        None,
    )
    _require(
        message_end is None
        or not any(
            isinstance(later.event, ToolCallEnd) for later in closing[message_end:]
        ),
        record,
        "a tool call is closed after the message",
    )
    # Rule 11: a cancel's turn_dequeued comes before recovery's closing records.
    dequeue_flags = [
        isinstance(earlier.event, Custom)
        for earlier in closing
        if (_is_dequeue(earlier) and _steered_id(earlier) is None)
        or isinstance(earlier.event, ToolCallEnd | ToolCallResult | TextMessageEnd)
    ]
    _require(
        dequeue_flags == sorted(dequeue_flags, reverse=True),
        record,
        "the terminal append closes an item before it dequeues a turn",
    )
    # Rule 11.
    _require(
        not any(
            isinstance(earlier.event, Custom) and earlier.event.name == TURN_QUEUED
            for earlier in append
        ),
        record,
        "an acceptance comes before recovery in one append",
    )
    if isinstance(event, RunError):
        if event.code in _LIBRARY_ERRORS:
            # CONTRACT.md §9.3.
            _require(
                event.metadata is not None and event.metadata.tack_kit.retryable,
                record,
                "a library RUN_ERROR code is always retryable",
            )
        if event.code == "turn_timeout":
            # CONTRACT.md §2.4.
            assert stream.run_started_at is not None
            _require(
                event.timestamp - stream.run_started_at > stream.run_max_ms,
                record,
                "turn_timeout within maxSeconds of RUN_STARTED",
            )
    # Rule 7: the run is closed from here on.
    stream.open_run = None
    following = stream.at(index + 1)
    cancelled = isinstance(event, RunFinished) and event.outcome.type == "cancelled"
    if stream.paused or (cancelled and stream.queue and not stream.sent):
        # Rule 6: the queue waits for a user's request.
        stream.paused = bool(stream.queue)
        _require(
            following is None
            or not _same_append(stream, record, following)
            or not isinstance(following.event, RunStarted),
            record,
            "a turn starts in the append that pauses the queue",
        )
    elif stream.queue:
        # Rule 6.
        _require(
            following is not None
            and _same_append(stream, record, following)
            and isinstance(following.event, RunStarted),
            record,
            "the next queued turn does not start in the terminal append",
        )


def _check_card(stream: _Stream, index: int, event: ActivitySnapshot) -> None:
    record = stream.records[index]
    content = event.content
    card = stream.cards.get(event.message_id)
    if isinstance(content, OpenCard):
        # Rules 19-21.
        _require(
            event.message_id not in stream.message_ids,
            record,
            "an open snapshot must be the card's first",
        )
        # Rule 20.
        _require(
            all(
                other.kind != event.activity_type or other.state != "open"
                for other in stream.cards.values()
            ),
            record,
            f"another {event.activity_type} card is open",
        )
        # Rule 22.
        _require(stream.open_message is None, record, "card inside a message")
        stream.message_ids.add(event.message_id)
        stream.cards[event.message_id] = _Card(event.activity_type, "open")
        return
    # Rule 21.
    if card is None or card.state != "open":
        pytest.fail(f"seq {record.seq}: snapshot for a card that is not open")
    _require(card.kind == event.activity_type, record, "card kind changed")
    card.state = content.state
    if isinstance(content, ExpiredCard):
        # Rule 20.
        following = stream.at(index + 1)
        _require(
            following is not None
            and _same_append(stream, record, following)
            and isinstance(following.event, ActivitySnapshot)
            and isinstance(following.event.content, OpenCard)
            and following.event.activity_type == event.activity_type,
            record,
            "expiry without a newer card of the same kind",
        )
        return
    # CONTRACT.md §5.2.
    previous = stream.records[index - 1]
    info: RunInfo | None = None
    if isinstance(previous.event, RunStarted):
        info = previous.event.metadata.tack_kit
    elif isinstance(previous.event, Custom) and previous.event.name == TURN_QUEUED:
        info = _queued(previous.event).info
    _require(
        _same_append(stream, previous, record)
        and isinstance(info, CardSource)
        and info.card_id == event.message_id
        and info.action == content.action,
        record,
        "an answered snapshot is written only with its answer's acceptance",
    )


def _check_custom(stream: _Stream, index: int, event: Custom) -> None:
    record = stream.records[index]
    if event.name == TURN_QUEUED:
        value = _queued(event)
        _require(
            value.turn_id not in stream.started | stream.dequeued
            and value.turn_id not in [other.turn_id for other in stream.queue],
            record,
            f"turn {value.turn_id} cannot be queued",
        )
        stream.queue.append(value)
        if isinstance(value.info, CardSource):
            following = stream.at(index + 1)
            _require(
                following is not None
                and isinstance(following.event, ActivitySnapshot)
                and isinstance(following.event.content, AnsweredCard),
                record,
                "a queued card answer is followed by its answered snapshot",
            )
        return
    if event.name == TURN_DEQUEUED:
        value = _dequeued(event)
        if value.reason == "steered":
            # CONTRACT.md §5.2.
            head = stream.queue[0] if stream.queue else None
            _require(stream.open_message is None, record, "steered inside a message")
            _require(
                head is not None
                and head.turn_id == value.turn_id
                and isinstance(head.info, TextSource),
                record,
                "a steered turn is the text turn at the head of the queue",
            )
            assert head is not None
            _check_user_text(stream, index + 1, head.text)
        if value.reason == "archived":
            # Rule 13.
            _require(
                bool(stream.queue) and stream.queue[0].turn_id == value.turn_id,
                record,
                "archive dequeues out of queue order",
            )
            _require(
                any(
                    isinstance(later.event, Custom)
                    and later.event.name == CONVERSATION_ARCHIVED
                    for later in _rest_of_append(stream, index)
                ),
                record,
                "an archived dequeue without conversation_archived in its append",
            )
        remaining = [other for other in stream.queue if other.turn_id != value.turn_id]
        _require(
            len(remaining) < len(stream.queue),
            record,
            f"turn {value.turn_id} is not queued",
        )
        stream.queue = remaining
        stream.sent = [turn for turn in stream.sent if turn != value.turn_id]
        stream.dequeued.add(value.turn_id)
        return
    if event.name == TURN_SENT_NOW:
        # CONTRACT.md §7.5.
        turn_id = TurnSentNowValue.model_validate(event.value).turn_id
        queued = [other.turn_id for other in stream.queue]
        _require(
            turn_id in queued
            and turn_id not in stream.sent
            and all(
                isinstance(other.info, TextSource)
                for other in stream.queue[: queued.index(turn_id) + 1]
            ),
            record,
            "a send now names a queued text turn with only text turns ahead",
        )
        _require(
            not _start_of_append(stream, index),
            record,
            "a send now is the first record of its append",
        )
        stream.sent = queued[: queued.index(turn_id) + 1]
        return
    # Rule 22.
    _require(stream.open_message is None, record, "CUSTOM inside a message")
    if event.name == CONVERSATION_ARCHIVED:
        # Rule 13.
        _require(not stream.queue, record, "turns still queued at archive")
        _require(not stream.open_tools, record, "tool call open at archive")
        following = stream.at(index + 1)
        _require(
            following is not None
            and _same_append(stream, record, following)
            and isinstance(following.event, RunFinished)
            and index + 2 == len(stream.records),
            record,
            "conversation_archived must be the log's last item",
        )
        _require(
            all(
                _dequeued(earlier.event).reason == "archived"
                for earlier in _start_of_append(stream, index)
                if isinstance(earlier.event, Custom)
                and earlier.event.name == TURN_DEQUEUED
            ),
            record,
            "the archive append dequeues a turn for another reason",
        )
        # Rule 13.
        kinds = [
            isinstance(earlier.event, Custom) and earlier.event.name == TURN_DEQUEUED
            for earlier in _start_of_append(stream, index)
            if not isinstance(earlier.event, RunStarted)
        ]
        _require(
            kinds == sorted(kinds, reverse=True),
            record,
            "the archive append closes an item before it dequeues a turn",
        )
        # Rule 13: an archive with no run open starts a run of its own.
        first = next(iter(_start_of_append(stream, index)), record)
        idle = isinstance(first.event, RunStarted) and isinstance(
            first.event.metadata.tack_kit, ServerSource
        )
        assert following is not None
        assert isinstance(following.event, RunFinished)
        _require(
            following.event.outcome.type == ("success" if idle else "cancelled"),
            following,
            "an idle archive succeeds and a busy archive is cancelled",
        )
