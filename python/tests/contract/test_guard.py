import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_fixtures import (
    BROKEN_ARCHIVES,
    BROKEN_STREAMS,
    FIXTURES_DIR,
    TERMINAL_APPENDS_WITH_WHOLE_ITEMS,
    VALID_FILES,
    broken_log,
    by_name,
    fixture_lines,
    reorder,
)

from tack_kit.contract import (
    TURN_QUEUED,
    TURN_SENT_NOW,
    ActivitySnapshot,
    Custom,
    EventRecord,
    IntentSource,
    OpenCard,
    RunStarted,
    RunStartedMeta,
    ServerSource,
)
from tack_kit.contract.fixtures import VALID_SUFFIX
from tack_kit.log.guard import RULES, LogViolationError, apply, replay
from tack_kit.log.state import (
    CardRow,
    ConversationState,
    OpenRun,
    QueueEntry,
    dump_state,
    load_state,
)

_EPOCH = 1_764_000_000_000

_Log = list[dict[str, Any]]
_Edit = Callable[[_Log], None]


def _records(name: str, edit: _Edit | None = None) -> list[EventRecord]:
    # Renumbered, so an edit may add or remove a record.
    path = FIXTURES_DIR / "valid" / f"{name}{VALID_SUFFIX}"
    log: _Log = [json.loads(line) for line in fixture_lines(path)]
    if edit is not None:
        edit(log)
    for seq, record in enumerate(log, start=1):
        record["seq"] = seq
    return [EventRecord.model_validate_json(json.dumps(record)) for record in log]


@pytest.mark.parametrize("path", by_name(VALID_FILES))
def test_a_valid_log_replays_to_a_closed_conversation(path: Path) -> None:
    records = [EventRecord.model_validate_json(line) for line in fixture_lines(path)]

    state = replay(records)

    assert state.last_seq == len(records)
    assert state.last_ts == records[-1].event.timestamp
    assert state.archived is path.name.startswith("archive-")
    assert (state.run, state.message, state.tools, state.queue) == (None, None, (), ())


# The guard rule each broken archive breaks.
_ARCHIVE_RULES = {
    "dequeue-out-of-order": "archive_dequeue_order",
    "dequeue-in-its-own-append": "archive_form",
    "dequeue-for-another-reason": "archive_form",
    "close-before-dequeue": "dequeue_order",
    "busy-archive-succeeds": "archive_outcome",
    "idle-archive-cancelled": "archive_outcome",
}


def test_every_broken_archive_has_its_rule() -> None:
    assert _ARCHIVE_RULES.keys() == BROKEN_ARCHIVES.keys()


@pytest.mark.parametrize("case", BROKEN_ARCHIVES)
def test_replay_refuses_a_broken_archive(case: str) -> None:
    name, edit, _ = BROKEN_ARCHIVES[case]

    with pytest.raises(LogViolationError) as refused:
        replay(broken_log(name, edit))

    assert refused.value.rule == _ARCHIVE_RULES[case]


# Leaves out the two that need a queued turn's RunInfo and text.
_STREAM_RULES = {
    "timeout-at-the-limit": "timeout_stamp",
    "timeout-too-early": "timeout_stamp",
    "parent-is-a-user-message": "parent",
    "parent-opens-after-the-call": "parent",
    "parent-unknown": "parent",
    "result-in-its-own-append": "tool_result",
    "message-closed-before-tool": "closing_order",
    "dequeue-after-recovery-closes": "dequeue_order",
    "acceptance-before-recovery": "recovery_first",
    "tools-closed-out-of-start-order": "closing_order",
    "library-error-not-retryable": "retryable",
    "library-error-without-retryable": "retryable",
    "steered-out-of-queue-order": "steered",
    "steered-turn-is-not-text": "steered",
    "steered-inside-a-message": "steered",
    "steered-message-is-another": "steered",
    "steered-message-in-its-own-append": "steered",
    "sent-now-of-a-running-turn": "sent_now",
    "sent-now-of-an-intent": "sent_now",
    "sent-now-behind-an-intent": "sent_now",
    "sent-now-twice": "sent_now",
    "sent-turns-start-behind-a-server-run": "sent_now",
    "sent-now-after-a-closing": "sent_now",
    "sent-now-inside-an-append": "sent_now",
    "sent-turn-joins-late": "sent_now",
}


@pytest.mark.parametrize("case", _STREAM_RULES)
def test_replay_refuses_a_broken_stream(case: str) -> None:
    name, edit, _ = BROKEN_STREAMS[case]

    with pytest.raises(LogViolationError) as refused:
        replay(broken_log(name, edit))

    assert refused.value.rule == _STREAM_RULES[case]


@pytest.mark.parametrize("case", TERMINAL_APPENDS_WITH_WHOLE_ITEMS)
def test_closing_order_binds_only_items_open_before_the_append(case: str) -> None:
    name, edit = TERMINAL_APPENDS_WITH_WHOLE_ITEMS[case]

    assert replay(broken_log(name, edit)).run is None


def test_a_known_append_start_parts_records_that_share_a_timestamp() -> None:
    records = broken_log("cancel-mid-message", reorder(range(9, 12), [11, 9, 10]))

    assert replay(records, append_starts={10}).run is None
    with pytest.raises(LogViolationError, match="closing_order"):
        replay(records)


def _event(log: _Log, index: int) -> dict[str, Any]:
    return log[index]["event"]


def _delete(*indexes: int) -> _Edit:
    def edit(log: _Log) -> None:
        for index in sorted(indexes, reverse=True):
            del log[index]

    return edit


def _set(index: int, **fields: Any) -> _Edit:
    def edit(log: _Log) -> None:
        _event(log, index).update(fields)

    return edit


def _join_append(into: int, *indexes: int) -> _Edit:
    # The records join the append of record `into`.
    def edit(log: _Log) -> None:
        for index in indexes:
            _event(log, index)["timestamp"] = _event(log, into)["timestamp"]

    return edit


def _swap(first: int, second: int) -> _Edit:
    def edit(log: _Log) -> None:
        log[first], log[second] = log[second], log[first]

    return edit


def _replace(index: int, **event: Any) -> _Edit:
    def edit(log: _Log) -> None:
        log[index]["event"] = {"timestamp": _event(log, index)["timestamp"], **event}

    return edit


def _again(index: int, later_ms: int) -> _Edit:
    def edit(log: _Log) -> None:
        event = dict(_event(log, index))
        event["timestamp"] = _event(log, -1)["timestamp"] + later_ms
        log.append({"event": event})

    return edit


def _insert(index: int, **event: Any) -> _Edit:
    def edit(log: _Log) -> None:
        stamp = _event(log, index)["timestamp"]
        log.insert(index, {"event": {"timestamp": stamp, **event}})

    return edit


def _info(index: int, **info: Any) -> _Edit:
    def edit(log: _Log) -> None:
        _event(log, index)["metadata"]["tack-kit"] = info

    return edit


def _value(index: int, **fields: Any) -> _Edit:
    def edit(log: _Log) -> None:
        _event(log, index)["value"].update(fields)

    return edit


def _content(index: int, **fields: Any) -> _Edit:
    def edit(log: _Log) -> None:
        _event(log, index)["content"].update(fields)

    return edit


def _both(*edits: _Edit) -> _Edit:
    def edit(log: _Log) -> None:
        for step in edits:
            step(log)

    return edit


def _shift(index: int, ms: int) -> _Edit:
    def edit(log: _Log) -> None:
        _event(log, index)["timestamp"] += ms

    return edit


_OTHER_ACTIONS = [{"id": "yes", "label": "Save it", "role": "primary"}]

# One rule broken each, by 0-based record index.
_BROKEN = {
    "an event before the first run": ("text-turn", _delete(0, 1, 2, 3), "outside_run"),
    "a run starts inside another": ("intent-chip", _delete(7), "run_open"),
    "an append after the archive": ("archive-while-idle", _again(0, 1000), "archived"),
    "a timestamp goes back": ("text-turn", _shift(5, -1000), "timestamp"),
    "a second message opens": (
        "text-turn",
        _replace(5, type="TEXT_MESSAGE_START", messageId="a2", role="assistant"),
        "message_overlap",
    ),
    "content for another message": (
        "text-turn",
        _set(5, messageId="a9"),
        "message_not_open",
    ),
    "the end of another message": (
        "text-turn",
        _set(8, messageId="a9"),
        "message_not_open",
    ),
    "a user message without content": ("text-turn", _delete(2), "user_text"),
    "a user message with two deltas": (
        "text-turn",
        _replace(3, type="TEXT_MESSAGE_CONTENT", messageId="u1", delta="again"),
        "user_text",
    ),
    "a text turn that starts with the reply": (
        "text-turn",
        _both(_delete(1, 2, 3), _shift(1, -100)),
        "user_text",
    ),
    "a user message inside a run": (
        "turn-failed",
        _both(_set(4, role="user"), _shift(4, 200), _shift(5, 100)),
        "user_text",
    ),
    "a card turn without its answer": (
        "card-open-answered",
        _delete(10),
        "answered_card",
    ),
    "an answer with another action": (
        "card-open-answered",
        _content(10, action="no"),
        "answered_card",
    ),
    "an answer for another card": (
        "card-expired-by-newer",
        _info(
            19,
            source="card",
            clientTurnId="k3",
            cardId="card1",
            action="send",
            maxSeconds=600,
        ),
        "answered_card",
    ),
    "an answered snapshot without an answer": (
        "card-open-answered",
        _info(9, source="server", maxSeconds=600),
        "answered_card",
    ),
    "a queued answer without its snapshot": (
        "card-answer-during-open-message",
        _delete(16),
        "answered_card",
    ),
    "a result without its end": ("tool-without-label", _delete(5), "tool_result"),
    "an end without its result": ("tool-without-label", _delete(6), "tool_result"),
    "a result for another call": (
        "tool-without-label",
        _set(6, toolCallId="x9"),
        "tool_result",
    ),
    "the end of an unknown call": (
        "tool-without-label",
        _both(_set(5, toolCallId="x9"), _set(6, toolCallId="x9")),
        "tool_not_open",
    ),
    "a call that starts twice": (
        "tool-call-overlap",
        _set(6, toolCallId="x1"),
        "tool_open",
    ),
    "a message left open": ("text-turn", _delete(8), "items_open"),
    "a tool call left open": ("tool-without-label", _delete(5, 6), "items_open"),
    "the end of another run": ("text-turn", _set(9, runId="t9"), "wrong_run"),
    "a queued turn that jumps the queue": (
        "queued-two-text-turns-fifo",
        _both(_value(5, turnId="t3"), _value(6, turnId="t2")),
        "queue_order",
    ),
    "a queued turn that starts as another source": (
        "run-error-turn-lost",
        _info(9, source="server", maxSeconds=600),
        "queue_order",
    ),
    "a user turn that starts unannounced": (
        "queued-two-text-turns-fifo",
        _both(_set(13, runId="t9"), _set(20, runId="t9")),
        "unannounced_turn",
    ),
    "the queue does not start with the end": (
        "queued-two-text-turns-fifo",
        _shift(12, -50),
        "queue_start",
    ),
    "a turn queued twice": (
        "queued-two-text-turns-fifo",
        _value(6, turnId="t2"),
        "queue",
    ),
    "a dequeue of a turn that does not wait": (
        "queued-then-dequeued",
        _value(8, turnId="t9"),
        "queue",
    ),
    "a cancelled card answer": (
        "archive-while-busy",
        _both(_value(19, reason="cancelled"), _value(20, reason="cancelled")),
        "queue",
    ),
    "a card opens twice": (
        "card-expired-by-newer",
        _set(17, messageId="card1"),
        "card_first",
    ),
    "a second open card of a kind": (
        "card-expired-by-newer",
        _delete(16),
        "card_kind_open",
    ),
    "an expiry without a newer card": (
        "card-expired-by-newer",
        _delete(17),
        "card_expiry",
    ),
    "an expiry for a newer card of another kind": (
        "card-expired-by-newer",
        _set(17, activityType="other_draft"),
        "card_expiry",
    ),
    "a snapshot for an unknown card": (
        "card-expired-by-newer",
        _set(16, messageId="card9"),
        "card_not_open",
    ),
    "a snapshot after a final state": (
        "card-expired-by-newer",
        _both(
            _info(
                19,
                source="card",
                clientTurnId="k3",
                cardId="card1",
                action="send",
                maxSeconds=600,
            ),
            _set(20, messageId="card1"),
        ),
        "card_not_open",
    ),
    "a card changes its kind": (
        "card-open-answered",
        _set(10, activityType="other_kind"),
        "card_kind",
    ),
    "a card changes its data": (
        "card-open-answered",
        _content(10, data={"title": "Save?"}),
        "card_content",
    ),
    "a card changes a number in its data into a truth value": (
        "card-open-answered",
        _both(_content(7, data={"count": 1}), _content(10, data={"count": True})),
        "card_content",
    ),
    "a card changes its actions": (
        "card-open-answered",
        _content(10, actions=_OTHER_ACTIONS),
        "card_content",
    ),
    "a card opens inside a message": (
        "card-open-answered",
        _swap(6, 7),
        "inside_message",
    ),
    "a card expires inside a message": (
        "card-expired-by-newer",
        _delete(15),
        "inside_message",
    ),
    "an app event inside a message": (
        "text-turn",
        _replace(5, type="CUSTOM", name="acme.note", value={}),
        "inside_message",
    ),
    "the archive notice inside a message": (
        "text-turn",
        _replace(5, type="CUSTOM", name="tack-kit.conversation_archived", value={}),
        "inside_message",
    ),
    "an archive with a turn still waiting": (
        "archive-while-busy",
        _delete(20),
        "archive_form",
    ),
    "an archive with a tool call open": (
        "archive-while-busy",
        _delete(21, 22),
        "items_open",
    ),
    "a run in the append that archives": (
        "archive-while-idle",
        _again(8, 0),
        "archived",
    ),
    "an idle archive as a user's run": (
        "archive-while-idle",
        _info(8, source="intent", clientTurnId="k2", intent="refresh", maxSeconds=600),
        "archive_form",
    ),
    "an idle archive after another event of its run": (
        "archive-while-idle",
        _insert(9, type="CUSTOM", name="acme.note", value={}),
        "archive_form",
    ),
    "a turn archived in the append that starts it": (
        "archive-while-idle",
        _both(
            _delete(4, 5, 6, 7, 8),
            _set(4, timestamp=_EPOCH + 100),
            _set(5, timestamp=_EPOCH + 100, runId="t1", outcome={"type": "cancelled"}),
        ),
        "archive_form",
    ),
    "an intent archived in the append that starts it": (
        "archive-while-idle",
        _both(
            _info(
                8, source="intent", clientTurnId="k2", intent="refresh", maxSeconds=600
            ),
            _set(10, outcome={"type": "cancelled"}),
        ),
        "archive_form",
    ),
    "an idle archive in the append that ends a run": (
        "archive-while-idle",
        _both(_shift(8, -100), _shift(9, -100), _shift(10, -100)),
        "archive_form",
    ),
    "a turn steered past the head of the queue": (
        "steer-mid-run",
        _delete(10, 11, 12, 13),
        "steered",
    ),
    "a cancel that starts a waiting user turn": (
        "cancel-mid-message",
        _join_append(11, 12, 13, 14, 15),
        "paused",
    ),
    "a paused queue that starts its second user turn": (
        "paused-queue-remove-and-send-now",
        _set(14, runId="t3"),
        "paused",
    ),
    "a run of its own that ends in a later append": (
        "paused-queue-remove-and-send-now",
        _set(13, timestamp=1_764_000_000_850),
        "paused",
    ),
    "a run of its own that writes a message": (
        "paused-queue-remove-and-send-now",
        _insert(12, type="TEXT_MESSAGE_START", messageId="m9", role="assistant"),
        "paused",
    ),
    "a run of its own that does not succeed": (
        "paused-queue-remove-and-send-now",
        _set(13, outcome={"type": "cancelled"}),
        "paused",
    ),
    "a turn never queued that starts while the queue is paused": (
        "cancel-mid-message",
        _set(12, runId="t9"),
        "unannounced_turn",
    ),
    "an archive that does not end its run": (
        "archive-while-idle",
        _replace(10, type="RUN_ERROR", code="app_failed", message="No."),
        "archive_form",
    ),
}


@pytest.mark.parametrize("case", _BROKEN)
def test_replay_refuses_a_log_that_breaks_a_rule(case: str) -> None:
    name, edit, rule = _BROKEN[case]

    with pytest.raises(LogViolationError) as refused:
        replay(_records(name, edit))

    assert refused.value.rule == rule
    assert str(refused.value) == f"{refused.value.rule}: {RULES[refused.value.rule]}"


def test_replay_refuses_a_gap_in_seq() -> None:
    records = _records("text-turn")

    with pytest.raises(LogViolationError, match="seq"):
        replay([*records[:4], *records[5:]])


def test_replay_refuses_a_log_stamped_before_the_conversation_began() -> None:
    records = _records("text-turn")

    assert replay(records, created_at=_EPOCH + 100).last_seq == 10
    with pytest.raises(LogViolationError, match="timestamp"):
        replay(records, created_at=_EPOCH + 101)


def test_one_append_has_one_timestamp() -> None:
    records = _records("text-turn")
    start = ConversationState(last_ts=_EPOCH)

    with pytest.raises(LogViolationError, match="timestamp"):
        apply(start, {}, [record.event for record in records[:5]])


def test_an_empty_append_changes_nothing() -> None:
    archived = replay(_records("archive-while-idle"))

    assert apply(archived, {}, []).state is archived


def test_the_state_holds_what_is_open_and_who_waits() -> None:
    state = replay(_records("cancel-mid-message")[:8])

    assert state == ConversationState(
        last_ts=_EPOCH + 500,
        last_seq=8,
        run=OpenRun(
            turn_id="t1",
            source="text",
            started_ms=_EPOCH + 100,
            deadline_ms=_EPOCH + 100 + 600_000,
        ),
        message="a1",
        tools=("x1",),
        queue=(QueueEntry("t2", "text"),),
    )
    assert load_state(dump_state(state)) == state


def test_the_queue_keeps_its_order_and_each_turn_its_source() -> None:
    state = replay(_records("archive-while-busy")[:19])

    assert state.queue == (QueueEntry("t3", "text"), QueueEntry("t4", "card"))
    assert state.tools == ("x1",)


def test_tool_calls_stay_in_the_order_they_started() -> None:
    records = _records("tool-call-overlap")

    assert replay(records[:7]).tools == ("x1", "x2")
    assert replay(records[:10]).tools == ("x2",)


def test_a_run_started_from_the_queue_is_the_open_run() -> None:
    state = replay(_records("run-error-turn-lost")[:10])

    assert state.run == OpenRun(
        turn_id="t2",
        source="intent",
        started_ms=_EPOCH + 500,
        deadline_ms=_EPOCH + 500 + 600_000,
    )
    assert (state.message, state.queue) == (None, ())


def test_an_append_reports_the_cards_it_changed() -> None:
    records = _records("card-expired-by-newer")
    before = replay(records[:16])
    opened = records[7].event
    assert isinstance(opened, ActivitySnapshot)
    assert isinstance(opened.content, OpenCard)
    card1 = CardRow("card1", "reply_draft", "open", opened.content)

    applied = apply(before, {"card1": card1}, [records[16].event, records[17].event])

    assert before.open_cards == {"reply_draft": "card1"}
    assert applied.state.open_cards == {"reply_draft": "card2"}
    assert {row.card_id: row.state for row in applied.cards.values()} == {
        "card1": "expired",
        "card2": "open",
    }
    assert applied.cards["card1"].opened == card1.opened
    assert applied.cards["card2"].kind == "reply_draft"


def test_an_answered_card_is_no_longer_the_open_card_of_its_kind() -> None:
    records = _records("card-open-answered")

    assert replay(records[:9]).open_cards == {"confirm": "card1"}
    assert replay(records).open_cards == {}


def test_an_app_cannot_write_a_library_notice() -> None:
    running = replay(_records("text-turn")[:4])
    notice = Custom(
        timestamp=running.last_ts,
        name=TURN_QUEUED,
        value={
            "turnId": "t2",
            "info": {
                "source": "intent",
                "clientTurnId": "k2",
                "intent": "refresh",
                "maxSeconds": 600,
            },
        },
    )

    assert apply(running, {}, [notice]).state.queue == (QueueEntry("t2", "intent"),)
    with pytest.raises(LogViolationError, match="reserved_name"):
        apply(running, {}, [notice], writer="app")


def test_an_app_writes_its_own_events() -> None:
    running = replay(_records("text-turn")[:4])
    event = Custom(timestamp=running.last_ts + 5, name="acme.note", value={"n": 1})

    applied = apply(running, {}, [event], writer="app")

    assert (applied.state.last_seq, applied.state.last_ts) == (5, running.last_ts + 5)


def test_an_archive_drops_the_server_runs_that_wait() -> None:
    records = _records("archive-running-server-run")
    busy = replay(records[:11])
    held = replace(busy, queue=(QueueEntry("s2", "server"), *busy.queue))

    applied = apply(held, {}, [record.event for record in records[11:]])

    assert held.queue == (QueueEntry("s2", "server"), QueueEntry("t2", "text"))
    assert (applied.state.archived, applied.state.queue) == (True, ())


def test_a_send_now_never_names_a_server_run() -> None:
    # CONTRACT.md §5.1 rule 8.
    records = _records("send-now-sends-the-queue-together")
    before = replay(records[:8])
    kept = replace(before, queue=(before.queue[0], QueueEntry("s9", "server")))
    notice = Custom(
        timestamp=before.last_ts + 100, name=TURN_SENT_NOW, value={"turnId": "s9"}
    )

    with pytest.raises(LogViolationError) as refused:
        apply(kept, {}, [notice])

    assert refused.value.rule == "sent_now"


_CARD_AHEAD = (
    QueueEntry("t2", "text"),
    QueueEntry("t3", "card"),
    QueueEntry("t4", "text"),
)


@pytest.mark.parametrize(
    ("turn_id", "queue"),
    [("t4", None), ("t5", None), ("t3", _CARD_AHEAD), ("t4", _CARD_AHEAD)],
    ids=["intent", "behind-an-intent", "card-answer", "behind-a-card-answer"],
)
def test_a_send_now_names_only_text_turns_with_text_turns_ahead(
    turn_id: str, queue: tuple[QueueEntry, ...] | None
) -> None:
    # Queue: text t2, text t3, intent t4, text t5. The notice stands alone, so nothing
    # else can refuse it.
    records = _records("send-now-sends-the-queue-together")
    queued = replay(records[:10])
    if queue is not None:
        queued = replace(queued, queue=queue)
    notice = Custom(
        timestamp=queued.last_ts + 100, name=TURN_SENT_NOW, value={"turnId": turn_id}
    )

    with pytest.raises(LogViolationError) as refused:
        apply(queued, {}, [notice])

    assert refused.value.rule == "sent_now"


def test_a_sent_turn_starts_as_the_text_turn_it_was_queued_as() -> None:
    records = _records("send-now-sends-the-queue-together")
    sent = replay(records[:11])
    ending = [record.event for record in records[11:13]]
    as_intent = RunStarted(
        timestamp=ending[0].timestamp,
        thread_id="c1",
        run_id="t2",
        metadata=RunStartedMeta(
            tack_kit=IntentSource(max_seconds=600, client_turn_id="k2", intent="go")
        ),
    )

    with pytest.raises(LogViolationError) as refused:
        apply(sent, {}, [*ending, as_intent])

    assert refused.value.rule == "sent_now"


def test_sent_turns_start_ahead_of_a_held_server_run() -> None:
    # CONTRACT.md §7.5.
    records = _records("send-now-sends-the-queue-together")
    sent = replay(records[:11])
    kept = replace(sent, queue=(QueueEntry("s9", "server"), *sent.queue))
    ending = [record.event for record in records[11:21]]
    server_first = [
        *ending[:2],
        RunStarted(
            timestamp=ending[0].timestamp,
            thread_id="c1",
            run_id="s9",
            metadata=RunStartedMeta(tack_kit=ServerSource(max_seconds=600)),
        ),
    ]

    assert apply(kept, {}, ending).state.queue == (
        QueueEntry("s9", "server"),
        *sent.queue[2:],
    )
    with pytest.raises(LogViolationError) as refused:
        apply(kept, {}, server_first)
    assert refused.value.rule == "sent_now"


@pytest.mark.parametrize(
    "queue",
    [
        (QueueEntry("t3", "intent"),),
        (QueueEntry("s9", "server"), QueueEntry("t3", "intent")),
        (QueueEntry("t3", "intent"), QueueEntry("s9", "server")),
    ],
)
def test_a_server_run_starts_only_from_the_queue_the_server_kept(
    queue: tuple[QueueEntry, ...],
) -> None:
    # Server run s1 is not in the queue.
    records = _records("server-run-held-behind-user-turns")
    kept = replace(replay(records[:17]), queue=queue)
    ending = [record.event for record in records[17:19]]

    with pytest.raises(LogViolationError) as refused:
        apply(kept, {}, ending)

    assert refused.value.rule == "queue_order"


def test_a_state_rebuilt_from_the_log_cannot_refuse_a_server_run() -> None:
    # CONTRACT.md §5.1 rule 8.
    records = _records("server-run-held-behind-user-turns")
    rebuilt = replay(records[:17])
    ending = [record.event for record in records[17:19]]
    kept = replace(rebuilt, queue=(QueueEntry("s1", "server"), *rebuilt.queue))

    assert apply(rebuilt, {}, ending, rebuilt=True).state.queue == rebuilt.queue
    assert apply(kept, {}, ending).state.queue == rebuilt.queue


def test_an_archive_stamped_like_the_append_before_it_needs_its_start_named() -> None:
    # Two appends may share a timestamp (§2.4), and the log does not tell them apart.
    at_once = _both(_shift(8, -100), _shift(9, -100), _shift(10, -100))
    records = _records("archive-while-idle", at_once)

    assert replay(records, append_starts={9}).archived is True
    with pytest.raises(LogViolationError, match="archive_form"):
        replay(records)


def test_one_append_may_hold_a_whole_turn() -> None:
    def at_once(log: _Log) -> None:
        for record in log:
            record["event"]["timestamp"] = _EPOCH

    assert replay(_records("text-turn", at_once)).last_seq == 10
