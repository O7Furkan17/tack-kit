import json
from dataclasses import replace
from itertools import count
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from kernel_harness import CALLER, EPOCH, Conversation
from tack_kit.contract import (
    CardAction,
    CardSource,
    IntentSource,
    TextSource,
    TurnStatus,
)
from tack_kit.contract.wire import MAX_SAFE_INTEGER
from tack_kit.log.guard import LogViolationError
from tack_kit.log.kernel import (
    Accept,
    Accepted,
    AppError,
    AppEvent,
    Archive,
    Cancel,
    Cancelled,
    CardOpen,
    Command,
    Delta,
    Done,
    Emit,
    Emitted,
    Fail,
    Fenced,
    Finish,
    MessageEnd,
    MessageStart,
    Plan,
    Recover,
    Refused,
    Renew,
    SendNow,
    SentNow,
    StartServerRun,
    Steer,
    Steered,
    SteeredTurn,
    ToolEnd,
    ToolStart,
    WithdrawServerRun,
)
from tack_kit.log.serialize import record_json
from tack_kit.log.state import OpenRun, QueueEntry, Source
from tack_kit.settings import Settings

_TTL = 30_000
# The default `turn_default_seconds`.
_RUN_MS = 600_000
_Refusal = Literal["intent_unknown", "invalid_args"] | None
_ACTIONS = (
    CardAction(id="no", label="No", role="dismiss"),
    CardAction(id="yes", label="Yes", role="primary"),
)


def _conversation(settings: Settings | None = None) -> Conversation:
    return Conversation((f"i{n}" for n in count(1)), settings)


def _text(
    key: str, text: str = "Hello", caller: str = CALLER, *, seconds: int = 600
) -> Accept:
    info = TextSource(client_turn_id=key, max_seconds=seconds)
    return Accept(caller, info, meaning_hash=f"{key}:{text}", text=text)


def _intent(key: str, refusal: _Refusal = None) -> Accept:
    info = IntentSource(max_seconds=600, client_turn_id=key, intent="refresh")
    return Accept(CALLER, info, meaning_hash=key, refusal=refusal)


def _answer(
    key: str, card_id: str, action: str = "yes", refusal: _Refusal = None
) -> Accept:
    info = CardSource(
        max_seconds=600, client_turn_id=key, card_id=card_id, action=action
    )
    return Accept(CALLER, info, meaning_hash=key, refusal=refusal)


def _running() -> Conversation:
    # Turn i1 runs; its user message is i2.
    conversation = _conversation()
    conversation.do(_text("k1"))
    return conversation


def _with_open_card() -> Conversation:
    # Turn i1 opened card i3 and ended.
    conversation = _running()
    conversation.do(Emit("i1", (CardOpen("confirm", _ACTIONS, {}),)))
    conversation.do(Finish("i1"))
    return conversation


def _wrote(conversation: Conversation, plan: Plan) -> list[str]:
    return conversation.events(plan)


def _payload(plan: Plan, index: int) -> dict[str, Any]:
    record = plan.append[index]
    return json.loads(record_json(record.seq, record.data))["event"]


def test_a_turn_starts_at_once_when_no_run_is_open() -> None:
    conversation = _conversation()

    plan = conversation.do(_text("k1"))

    assert plan.result == Accepted("i1", "running")
    assert (plan.dispatch, plan.stop) == ("i1", None)
    assert plan.state.run == OpenRun(
        "i1", "text", EPOCH + 100, EPOCH + 100 + _RUN_MS, EPOCH + 100 + _TTL
    )
    assert plan.last_active_at == EPOCH + 100
    assert [record.seq for record in plan.append] == [1, 2, 3, 4]


def test_a_turn_waits_behind_the_open_run() -> None:
    conversation = _running()

    plan = conversation.do(_text("k2"))

    assert plan.result == Accepted("i3", "queued")
    assert (plan.dispatch, plan.stop) == (None, None)
    assert plan.state.queue == (QueueEntry("i3", "text"),)
    assert plan.last_active_at == EPOCH + 200
    assert _wrote(conversation, plan) == ["CUSTOM tack-kit.turn_queued"]
    # An acceptance does not renew the lease.
    assert plan.state.run == OpenRun(
        "i1", "text", EPOCH + 100, EPOCH + 100 + _RUN_MS, EPOCH + 100 + _TTL
    )


def test_an_append_is_never_stamped_before_the_last_one() -> None:
    conversation = _running()

    plan = conversation.do(_text("k2"), after_ms=-50)

    assert _payload(plan, 0)["timestamp"] == EPOCH + 100
    assert plan.last_active_at == EPOCH + 100
    assert plan.state.last_ts == EPOCH + 100


def test_a_replay_returns_the_turn_and_writes_nothing() -> None:
    conversation = _running()
    conversation.do(_text("k2"))

    plan = conversation.do(_text("k2"))

    assert plan.result == Accepted("i3", "queued", created=False)
    assert (plan.append, plan.turns, plan.last_active_at) == ((), (), None)


_OTHER_ROUTE = Accept(
    CALLER,
    IntentSource(max_seconds=600, client_turn_id="k1", intent="refresh"),
    meaning_hash="k1:Hello",
)


@pytest.mark.parametrize("again", [_text("k1", "Other text"), _OTHER_ROUTE])
def test_a_key_used_for_another_request_is_a_conflict(again: Accept) -> None:
    conversation = _running()

    plan = conversation.do(again)

    assert plan.result == Refused("idempotency_conflict")
    assert plan.append == ()


def test_a_replay_is_answered_before_every_state_check() -> None:
    conversation = _conversation(Settings(queued_turns_max=1))
    conversation.do(_text("k1"))
    conversation.do(_text("k2"))

    assert conversation.do(_text("k2")).result == Accepted("i3", "queued", False)
    conversation.do(Archive())
    assert conversation.do(_text("k2")).result == Accepted("i3", "cancelled", False)
    assert conversation.do(_text("k1")).result == Accepted("i1", "cancelled", False)


def test_a_replay_reads_the_status_after_recovery() -> None:
    conversation = _running()
    conversation.do(_text("k2"))

    lost = conversation.do(_text("k1"), after_ms=_TTL)

    assert lost.result == Accepted("i1", "failed", created=False)
    assert conversation.do(_text("k2")).result == Accepted("i3", "running", False)


def test_an_archived_conversation_accepts_nothing() -> None:
    conversation = _with_open_card()
    conversation.do(Archive())

    for cmd in (_text("k2"), _intent("k3"), _answer("k4", "i3"), _answer("k5", "x")):
        plan = conversation.do(cmd)
        assert plan.result == Refused("conversation_archived")
        assert (plan.append, plan.turns) == ((), ())


@pytest.mark.parametrize("refusal", ["intent_unknown", "invalid_args"])
def test_an_intent_the_app_refuses_is_not_written(
    refusal: Literal["intent_unknown", "invalid_args"],
) -> None:
    conversation = _conversation()

    plan = conversation.do(_intent("k1", refusal))

    assert plan.result == Refused(refusal)
    assert (plan.append, plan.turns, plan.dispatch) == ((), (), None)


def test_a_card_answer_is_checked_in_the_contract_order() -> None:
    conversation = _with_open_card()
    full = Settings(queued_turns_max=1)

    # (2) the card exists, before (5) the arguments.
    unknown = conversation.do(_answer("k2", "i9", refusal="invalid_args"))
    assert unknown.result == Refused("card_not_found")
    # (4) the action is listed, before (5).
    action = conversation.do(_answer("k3", "i3", "maybe", refusal="invalid_args"))
    assert action.result == Refused("card_action_unknown")
    assert conversation.do(_answer("k4", "i3", refusal="invalid_args")).result == (
        Refused("invalid_args")
    )
    # (5) before (6) the capacity.
    conversation.settings = full
    conversation.do(_text("k5"))
    conversation.do(_text("k6"))
    assert conversation.do(_answer("k7", "i3", refusal="invalid_args")).result == (
        Refused("invalid_args")
    )
    refused = conversation.do(_answer("k8", "i3"))
    assert refused.result == Refused("turn_queue_full")
    assert (refused.append, refused.cards) == ((), ())


def test_a_card_is_answered_once() -> None:
    conversation = _with_open_card()

    first = conversation.do(_answer("k2", "i3", "no"))
    # (3) the card is open, before (4) the action.
    second = conversation.do(_answer("k3", "i3", "maybe"))

    assert first.result == Accepted("i4", "running")
    assert [(row.card_id, row.state) for row in first.cards] == [("i3", "answered")]
    assert _wrote(conversation, first) == ["RUN_STARTED i4", "ACTIVITY_SNAPSHOT"]
    assert _payload(first, 1)["content"] == {
        "state": "answered",
        "actions": [action.model_dump() for action in _ACTIONS],
        "data": {},
        "action": "no",
    }
    assert second.result == Refused("card_answered")


def test_an_expired_card_cannot_be_answered() -> None:
    conversation = _with_open_card()
    conversation.do(_text("k2"))
    newer = conversation.do(Emit("i4", (CardOpen("confirm", _ACTIONS, {"n": 2}),)))

    assert newer.result == Emitted(("i6",))
    assert _wrote(conversation, newer) == ["ACTIVITY_SNAPSHOT", "ACTIVITY_SNAPSHOT"]
    assert conversation.do(_answer("k3", "i3")).result == Refused("card_expired")
    assert conversation.do(_answer("k4", "i6")).result == Accepted("i7", "queued")


def test_the_queue_takes_queued_turns_max_user_turns() -> None:
    conversation = _conversation(Settings(queued_turns_max=2))
    conversation.do(_text("k1"))
    conversation.do(Emit("i1", (CardOpen("confirm", _ACTIONS, {}),)))
    # A waiting server run does not count; a card answer does.
    conversation.do(StartServerRun("job"))
    conversation.do(_answer("k2", "i3"))
    second = conversation.do(_text("k3"))

    third = conversation.do(_text("k4"))

    assert second.result == Accepted("i6", "queued")
    assert third.result == Refused("turn_queue_full")
    assert (third.append, third.turns, third.last_active_at) == ((), (), None)


def test_recovery_makes_room_before_the_new_turn_is_counted() -> None:
    conversation = _conversation(Settings(queued_turns_max=1))
    conversation.do(_text("k1"))
    conversation.do(_text("k2"))

    plan = conversation.do(_text("k3"), after_ms=_TTL)

    assert plan.result == Accepted("i5", "queued")
    assert _wrote(conversation, plan) == [
        "RUN_ERROR turn_lost",
        "RUN_STARTED i3",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "CUSTOM tack-kit.turn_queued",
    ]
    assert (plan.dispatch, plan.stop) == ("i3", "i1")
    assert plan.state.run == OpenRun(
        "i3",
        "text",
        conversation.now,
        conversation.now + _RUN_MS,
        conversation.now + _TTL,
    )


def test_a_new_turn_starts_in_the_append_that_ends_a_lost_run() -> None:
    conversation = _running()

    plan = conversation.do(_intent("k2"), after_ms=_TTL)

    assert plan.result == Accepted("i3", "running")
    assert _wrote(conversation, plan) == ["RUN_ERROR turn_lost", "RUN_STARTED i3"]
    assert (plan.dispatch, plan.stop) == ("i3", "i1")
    assert plan.state.run is not None
    assert plan.state.run.lease_expires_ms == conversation.now + _TTL


def test_a_caller_is_held_to_its_active_turns() -> None:
    conversation = _conversation(Settings(active_turns_max_per_caller=2))
    conversation.do(_text("k1"))

    assert conversation.do(_text("k2")).result == Accepted("i3", "queued")
    assert conversation.do(_text("k3")).result == Refused("rate_limited")
    assert conversation.do(_text("k4", caller="other")).result == (
        Accepted("i4", "queued")
    )


def test_turns_in_other_conversations_count_for_the_caller() -> None:
    conversation = _conversation(Settings(active_turns_max_per_caller=2))

    assert conversation.do(_text("k1"), active_turns=2).result == (
        Refused("rate_limited")
    )
    assert conversation.do(_text("k2"), active_turns=1).result == (
        Accepted("i1", "running")
    )


def test_a_turn_steered_into_a_server_run_counts_until_that_run_ends() -> None:
    # Server run i1 takes turns i2 and i3 into its run (§2.7).
    conversation = _conversation(Settings(active_turns_max_per_caller=2))
    conversation.do(StartServerRun("digest"))
    conversation.do(_text("k1"))
    conversation.do(_text("k2"))
    conversation.do(Steer("i1"))

    assert conversation.do(_text("k3")).result == Refused("rate_limited")
    # Recovery in the same command ends the run and the turns it took.
    plan = conversation.do(_text("k3"), after_ms=_TTL)
    assert plan.result == Accepted("i6", "running")


def test_a_full_queue_is_reported_before_the_callers_limit() -> None:
    limits = Settings(queued_turns_max=1, active_turns_max_per_caller=2)
    conversation = _conversation(limits)
    conversation.do(_text("k1", caller="other"))
    conversation.do(_text("k2", caller="other"))

    assert conversation.do(_text("k3"), active_turns=2).result == (
        Refused("turn_queue_full")
    )


def test_a_turn_recovery_ended_no_longer_counts_for_its_caller() -> None:
    conversation = _conversation(Settings(active_turns_max_per_caller=1))
    conversation.do(_text("k1"))

    plan = conversation.do(_text("k2"), after_ms=_TTL)

    assert plan.result == Accepted("i3", "running")


def test_a_turn_recovery_ended_counts_only_for_its_own_caller() -> None:
    conversation = _conversation(Settings(active_turns_max_per_caller=1))
    conversation.do(_text("k1", caller="other"))

    plan = conversation.do(_text("k2"), after_ms=_TTL, active_turns=1)

    assert plan.result == Refused("rate_limited")
    assert conversation.events(plan) == ["RUN_ERROR turn_lost"]


def test_a_lease_is_measured_from_the_clock_reading_not_the_timestamp() -> None:
    conversation = _running()

    plan = conversation.do(Renew("i1"), after_ms=-50)

    assert plan.state.run is not None
    assert plan.state.run.lease_expires_ms == EPOCH + 50 + _TTL


def test_the_page_context_lives_until_its_turn_ends_or_is_dequeued() -> None:
    conversation = _running()
    waiting = Accept(
        CALLER,
        TextSource(max_seconds=600, client_turn_id="k2"),
        meaning_hash="k2",
        text="Hi",
        args={"a": 1},
        page_context={"url": "/a"},
    )
    conversation.do(waiting)
    conversation.do(_text("k3"))
    assert conversation.turns["i3"].page_context == {"url": "/a"}

    conversation.do(Finish("i1"))
    assert conversation.turns["i3"].page_context == {"url": "/a"}
    assert conversation.turns["i3"].args == {"a": 1}
    conversation.do(Cancel("i4"))
    conversation.do(Finish("i3"))

    assert conversation.turns["i3"].page_context is None
    assert conversation.turns["i3"].args == {"a": 1}
    assert [row.status for row in conversation.turns.values()] == [
        "succeeded",
        "succeeded",
        "cancelled",
    ]


@pytest.mark.parametrize(
    ("turn_id", "cmd", "after_ms"),
    [
        ("i1", Finish("i1"), 100),
        ("i1", Fail("i1"), 100),
        ("i1", Cancel("i1"), 100),
        ("i1", Recover(), _TTL),
        ("i1", Archive(), 100),
        ("i3", Cancel("i3"), 100),
        ("i3", Archive(), 100),
    ],
)
def test_the_page_context_is_deleted_however_its_turn_ends(
    turn_id: str, cmd: Finish | Fail | Cancel | Recover | Archive, after_ms: int
) -> None:
    conversation = _conversation()
    for key in ("k1", "k2"):
        info = TextSource(max_seconds=600, client_turn_id=key)
        conversation.do(
            Accept(CALLER, info, meaning_hash=key, text="Hi", page_context={"k": key})
        )
    assert conversation.turns["i1"].page_context == {"k": "k1"}
    assert conversation.turns["i3"].page_context == {"k": "k2"}

    conversation.do(cmd, after_ms=after_ms)

    assert conversation.turns[turn_id].status in ("succeeded", "failed", "cancelled")
    assert conversation.turns[turn_id].page_context is None


def test_a_lease_has_expired_at_its_expiry() -> None:
    conversation = _running()

    alive = conversation.do(Recover(), after_ms=_TTL - 1)
    lost = conversation.do(Recover(), after_ms=1)

    assert (alive.append, alive.result) == ((), Done())
    assert _wrote(conversation, lost) == ["RUN_ERROR turn_lost"]
    assert (lost.stop, lost.dispatch, lost.state.run) == ("i1", None, None)
    assert conversation.turns["i1"].status == "failed"
    assert _payload(lost, 0)["metadata"] == {"tack-kit": {"retryable": True}}


def test_a_deadline_has_passed_only_after_it() -> None:
    conversation = _conversation(Settings(lease_ttl_ms=999))
    conversation.do(_text("k1", seconds=1))
    conversation.do(Renew("i1"), after_ms=900)

    on_time = conversation.do(Recover(), after_ms=100)
    late = conversation.do(Recover(), after_ms=1)

    assert on_time.append == ()
    assert _wrote(conversation, late) == ["RUN_ERROR turn_timeout"]
    assert _payload(late, 0)["timestamp"] == EPOCH + 1101


def test_a_dead_worker_is_lost_however_late_recovery_comes() -> None:
    conversation = _conversation(Settings(lease_ttl_ms=999))
    conversation.do(_text("k1", seconds=1))

    plan = conversation.do(Recover(), after_ms=60_000)

    assert _wrote(conversation, plan) == ["RUN_ERROR turn_lost"]


def test_a_lease_that_ends_with_the_deadline_is_lost_not_timed_out() -> None:
    # Rule 11.
    conversation = _conversation(Settings(lease_ttl_ms=999))
    conversation.do(_text("k1", seconds=1))
    conversation.do(Renew("i1"), after_ms=1)

    plan = conversation.do(Recover(), after_ms=60_000)

    assert _wrote(conversation, plan) == ["RUN_ERROR turn_lost"]


def test_a_run_ends_at_its_own_duration_not_at_the_longest() -> None:
    # CONTRACT.md §5.3 rule 11.
    settings = Settings(turn_max_seconds=86_400, lease_ttl_ms=100_000_000)
    conversation = _conversation(settings)
    conversation.do(_text("k1", seconds=7_200))

    past_the_default = conversation.do(Recover(), after_ms=_RUN_MS + 1)
    on_time = conversation.do(Recover(), after_ms=7_200_000 - _RUN_MS - 1)
    late = conversation.do(Recover(), after_ms=1)

    assert (past_the_default.append, on_time.append) == ((), ())
    assert _wrote(conversation, late) == ["RUN_ERROR turn_timeout"]


def test_a_run_shorter_than_its_lease_times_out_even_when_its_worker_died() -> None:
    # CONTRACT.md §5.3 rule 11.
    conversation = _conversation()
    conversation.do(_text("k1", seconds=5))

    plan = conversation.do(Recover(), after_ms=_TTL)

    assert _wrote(conversation, plan) == ["RUN_ERROR turn_timeout"]


def test_a_queued_turn_runs_with_the_duration_it_was_accepted_with() -> None:
    conversation = _running()
    conversation.do(_text("k2", seconds=60))

    plan = conversation.do(Finish("i1"))

    assert _payload(plan, 1)["metadata"]["tack-kit"]["maxSeconds"] == 60
    assert plan.state.run is not None
    assert plan.state.run.deadline_ms == conversation.now + 60_000


def test_a_queued_run_keeps_its_duration_when_a_restart_lowers_the_longest() -> None:
    # CONTRACT.md §2.7.
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(StartServerRun("digest"))
    conversation.settings = Settings(turn_max_seconds=300)

    for turn in ("i1", "i3"):
        plan = conversation.do(Finish(turn))

        info = _payload(plan, 1)["metadata"]["tack-kit"]
        assert info["maxSeconds"] == 600, info
        assert plan.state.run is not None
        assert plan.state.run.deadline_ms == conversation.now + 600_000


def test_no_turn_is_given_more_than_the_longest_duration() -> None:
    conversation = _conversation(Settings(turn_max_seconds=60, turn_default_seconds=60))

    with pytest.raises(ValueError, match="turn_max_seconds"):
        conversation.do(_text("k1", seconds=61))
    with pytest.raises(ValueError, match="turn_max_seconds"):
        conversation.do(StartServerRun("digest", max_seconds=61))
    assert conversation.do(_text("k1", seconds=60)).result == Accepted("i1", "running")


def test_a_turn_may_run_shorter_than_its_request_names_but_never_longer() -> None:
    # CONTRACT.md §7.3.
    conversation = _conversation()
    longer = replace(_text("k1", seconds=301), requested_seconds=300)

    with pytest.raises(ValueError, match="longer than the request"):
        conversation.do(longer)
    shorter = replace(_text("k1", seconds=120), requested_seconds=300)
    assert conversation.do(shorter).result == Accepted("i1", "running")
    same = replace(_text("k2", seconds=300), requested_seconds=300)
    assert conversation.do(same).result == Accepted("i3", "queued")


@pytest.mark.parametrize("cmd", [Emit("i1", (MessageStart(),)), Renew("i1")])
def test_a_handlers_append_and_heartbeat_renew_the_lease(cmd: Emit | Renew) -> None:
    conversation = _running()

    plan = conversation.do(cmd, after_ms=_TTL - 1)

    assert plan.state.run is not None
    assert plan.state.run.lease_expires_ms == conversation.now + _TTL
    assert (plan.dispatch, plan.stop) == (None, None)
    assert conversation.do(Recover(), after_ms=_TTL - 1).append == ()


@pytest.mark.parametrize(
    "cmd", [Emit("i1", (MessageStart(),)), Finish("i1"), Fail("i1"), Renew("i1")]
)
def test_a_handler_is_fenced_once_its_lease_has_expired(
    cmd: Emit | Finish | Fail | Renew,
) -> None:
    conversation = _running()

    plan = conversation.do(cmd, after_ms=_TTL)

    assert plan.result == Fenced()
    assert _wrote(conversation, plan) == ["RUN_ERROR turn_lost"]
    assert plan.stop == "i1"


@pytest.mark.parametrize(
    "cmd", [Emit("i3", (MessageStart(),)), Finish("i3"), Fail("i3"), Renew("i3")]
)
def test_only_the_open_runs_handler_writes(cmd: Emit | Finish | Fail | Renew) -> None:
    conversation = _running()
    conversation.do(_text("k2"))

    plan = conversation.do(cmd)

    assert plan.result == Fenced()
    assert plan.append == ()
    assert plan.state == conversation.state


def test_a_handler_is_fenced_when_no_run_is_open() -> None:
    conversation = _running()
    conversation.do(Finish("i1"))

    assert conversation.do(Finish("i1")).result == Fenced()
    assert conversation.do(Renew("i1")).result == Fenced()


def test_a_finished_run_starts_the_next_and_stops_nothing() -> None:
    conversation = _running()
    conversation.do(_text("k2"))

    plan = conversation.do(Finish("i1"))

    assert plan.result == Done()
    assert (plan.dispatch, plan.stop) == ("i3", None)
    assert plan.state.run == OpenRun(
        "i3",
        "text",
        conversation.now,
        conversation.now + _RUN_MS,
        conversation.now + _TTL,
    )
    assert [(row.turn_id, row.status) for row in plan.turns] == [
        ("i1", "succeeded"),
        ("i3", "running"),
    ]


def test_a_cancel_of_an_unknown_turn_writes_nothing() -> None:
    conversation = _running()

    plan = conversation.do(Cancel("i9"))

    assert (plan.result, plan.append) == (Refused("turn_not_found"), ())


def test_a_cancel_of_an_ended_turn_returns_its_final_status() -> None:
    conversation = _running()
    conversation.do(Finish("i1"))
    server = conversation.do(StartServerRun("job"))
    conversation.do(Finish("i3"))

    assert server.result == Accepted("i3", "running")
    for turn_id in ("i1", "i3"):
        plan = conversation.do(Cancel(turn_id))
        assert (plan.result, plan.append) == (Cancelled("succeeded"), ())


def test_a_waiting_card_answer_and_a_running_server_run_cannot_be_cancelled() -> None:
    conversation = _with_open_card()
    conversation.do(StartServerRun("job"))
    conversation.do(_answer("k2", "i3"))

    for turn_id in ("i4", "i5"):
        plan = conversation.do(Cancel(turn_id))
        assert (plan.result, plan.append) == (Refused("turn_not_cancellable"), ())


def test_a_server_run_that_never_started_is_unknown_to_cancel() -> None:
    # CONTRACT.md §5.4 rule 12.
    conversation = _running()
    conversation.do(StartServerRun("sync"))
    conversation.do(StartServerRun("report", key="r1"))
    conversation.do(StartServerRun("digest"))
    conversation.do(WithdrawServerRun("report", "r1"))
    held = conversation.do(Cancel("i3"))
    conversation.do(Archive())

    assert (held.result, held.append) == (Refused("turn_not_found"), ())
    for turn_id in ("i4", "i5"):
        plan = conversation.do(Cancel(turn_id))
        assert (plan.result, plan.append) == (Refused("turn_not_found"), ())


def test_a_waiting_intent_is_dequeued() -> None:
    conversation = _running()
    conversation.do(_intent("k2"))

    plan = conversation.do(Cancel("i3"))

    assert plan.result == Cancelled("cancelled")
    assert _wrote(conversation, plan) == ["CUSTOM tack-kit.turn_dequeued"]
    assert _payload(plan, 0)["value"] == {"turnId": "i3", "reason": "cancelled"}
    assert (plan.state.queue, plan.stop, plan.dispatch) == ((), None, None)
    assert conversation.turns["i3"].status == "cancelled"


def test_a_running_turn_is_ended_by_its_cancel() -> None:
    conversation = _running()
    conversation.do(Emit("i1", (MessageStart(), ToolStart("Reading"))))

    plan = conversation.do(Cancel("i1"))

    assert plan.result == Cancelled("cancelled")
    assert _wrote(conversation, plan) == [
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED cancelled i1",
    ]
    assert (plan.stop, plan.dispatch) == ("i1", None)
    assert conversation.turns["i1"].status == "cancelled"
    assert conversation.do(Cancel("i1")).result == Cancelled("cancelled")


def test_a_running_card_answer_can_be_cancelled() -> None:
    conversation = _with_open_card()
    conversation.do(_answer("k2", "i3"))

    plan = conversation.do(Cancel("i4"))

    assert plan.result == Cancelled("cancelled")
    assert conversation.events(plan) == ["RUN_FINISHED cancelled i4"]


def test_a_cancel_ends_a_run_that_recovery_would_have_ended() -> None:
    conversation = _running()

    plan = conversation.do(Cancel("i1"), after_ms=_TTL * 100)

    assert plan.result == Cancelled("cancelled")
    assert _wrote(conversation, plan) == ["RUN_FINISHED cancelled i1"]


def test_a_cancel_that_writes_nothing_leaves_recovery_to_write() -> None:
    conversation = _with_open_card()
    conversation.do(_text("k2"))
    conversation.do(_answer("k3", "i3"))
    lost = ["RUN_ERROR turn_lost", "RUN_STARTED i6"]

    refused = conversation.do(Cancel("i6"), after_ms=_TTL)

    assert refused.result == Refused("turn_not_cancellable")
    assert _wrote(conversation, refused) == lost
    ended = conversation.do(Cancel("i1"), after_ms=_TTL)
    assert ended.result == Cancelled("succeeded")
    assert _wrote(conversation, ended) == ["RUN_ERROR turn_lost"]
    conversation.do(_text("k4"))
    unknown = conversation.do(Cancel("i99"), after_ms=_TTL)
    assert unknown.result == Refused("turn_not_found")
    assert _wrote(conversation, unknown) == ["RUN_ERROR turn_lost"]


def test_an_archive_ends_a_run_that_recovery_would_have_ended() -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(StartServerRun("job"))

    plan = conversation.do(Archive(), after_ms=_TTL * 100)

    assert plan.result == Done()
    assert _wrote(conversation, plan) == [
        "CUSTOM tack-kit.turn_dequeued",
        "CUSTOM tack-kit.conversation_archived",
        "RUN_FINISHED cancelled i1",
    ]
    assert (plan.stop, plan.dispatch) == ("i1", None)
    assert (plan.state.archived, plan.state.run, plan.state.queue) == (True, None, ())
    assert {row.turn_id: row.status for row in plan.turns} == {
        "i1": "cancelled",
        "i3": "cancelled",
    }
    assert plan.forget == ("i4",)


def test_an_archive_of_an_idle_conversation_has_no_handler() -> None:
    conversation = _conversation()

    plan = conversation.do(Archive())

    assert _wrote(conversation, plan) == [
        "RUN_STARTED i1",
        "CUSTOM tack-kit.conversation_archived",
        "RUN_FINISHED success i1",
    ]
    assert (plan.dispatch, plan.stop, plan.last_active_at) == (None, None, None)
    assert [(row.turn_id, row.status) for row in plan.turns] == [("i1", "succeeded")]
    assert conversation.do(Cancel("i1")).result == Cancelled("succeeded")


# CONTRACT.md §2.7.
_DEFAULTS = [
    pytest.param(Settings(turn_default_seconds=900), 900, id="set"),
    pytest.param(Settings(turn_max_seconds=300), 300, id="lowered-ceiling"),
]


@pytest.mark.parametrize(("settings", "seconds"), _DEFAULTS)
def test_an_idle_archive_run_has_the_default_duration(
    settings: Settings, seconds: int
) -> None:
    # CONTRACT.md §4.1.
    conversation = _conversation(settings)

    plan = conversation.do(Archive())

    assert _payload(plan, 0)["metadata"]["tack-kit"] == {
        "source": "server",
        "maxSeconds": seconds,
    }


def test_a_second_archive_writes_nothing() -> None:
    conversation = _running()
    conversation.do(Archive())

    plan = conversation.do(Archive())

    assert (plan.result, plan.append, plan.turns) == (Done(), (), ())
    assert conversation.do(Emit("i1", (MessageStart(),))).result == Fenced()
    assert conversation.do(Recover(), after_ms=_TTL * 100).append == ()


def test_a_server_run_starts_at_once_or_waits_without_a_record() -> None:
    conversation = _conversation()

    started = conversation.do(StartServerRun("digest", {"day": 1}))
    held = conversation.do(StartServerRun("digest"))

    assert started.result == Accepted("i1", "running")
    assert _wrote(conversation, started) == ["RUN_STARTED i1"]
    assert (started.dispatch, started.last_active_at) == ("i1", None)
    assert started.state.run == OpenRun(
        "i1", "server", EPOCH + 100, EPOCH + 100 + _RUN_MS, EPOCH + 100 + _TTL
    )
    assert (conversation.turns["i1"].job, conversation.turns["i1"].args) == (
        "digest",
        {"day": 1},
    )
    assert held.result == Accepted("i2", "queued")
    assert (held.append, held.dispatch) == ((), None)
    assert held.state.queue == (QueueEntry("i2", "server"),)
    assert held.state.last_seq == 1


@pytest.mark.parametrize(("settings", "seconds"), _DEFAULTS)
def test_a_server_run_has_the_duration_the_app_names_or_the_default(
    settings: Settings, seconds: int
) -> None:
    conversation = _conversation(settings)

    named = conversation.do(StartServerRun("digest", max_seconds=seconds - 1))
    conversation.do(StartServerRun("digest"))
    default = conversation.do(Finish("i1"))

    assert _payload(named, 0)["metadata"]["tack-kit"]["maxSeconds"] == seconds - 1
    assert _payload(default, 1)["metadata"]["tack-kit"]["maxSeconds"] == seconds


def test_a_request_with_the_key_of_a_held_server_run_joins_it() -> None:
    # CONTRACT.md §5.1 rule 8.
    conversation = _running()
    first = conversation.do(StartServerRun("report", {"n": 1}, key="r1"))
    conversation.do(_text("k2"))

    merged = conversation.do(
        StartServerRun("report", {"n": 2}, max_seconds=900, key="r1")
    )

    assert first.result == Accepted("i3", "queued")
    assert merged.result == Accepted("i3", "queued", created=False)
    assert (merged.append, merged.last_active_at) == ((), None)
    assert merged.state.queue == (QueueEntry("i3", "server"), QueueEntry("i4", "text"))
    started = conversation.do(Finish("i1"))
    assert _payload(started, 1)["metadata"]["tack-kit"]["maxSeconds"] == 900
    assert conversation.turns["i3"].args == {"n": 2}


def test_a_merge_without_arguments_or_duration_takes_none_and_the_default() -> None:
    conversation = _running()
    conversation.do(StartServerRun("report", {"n": 1}, max_seconds=900, key="r1"))
    conversation.do(StartServerRun("report", key="r1"))

    started = conversation.do(Finish("i1"))

    assert _payload(started, 1)["metadata"]["tack-kit"]["maxSeconds"] == 600
    assert conversation.turns["i3"].args is None


def test_a_request_in_the_step_that_starts_the_held_run_gets_a_new_one() -> None:
    # Recovery starts the held run first, so nothing merges into it.
    conversation = _running()
    conversation.do(StartServerRun("report", {"n": 1}, key="r1"))

    plan = conversation.do(StartServerRun("report", {"n": 2}, key="r1"), after_ms=_TTL)

    assert conversation.events(plan)[:2] == ["RUN_ERROR turn_lost", "RUN_STARTED i3"]
    assert plan.result == Accepted("i4", "queued")
    assert conversation.turns["i3"].args == {"n": 1}


# Every way a keyed server run ends, with the step's clock (§5.3).
_ENDS = [
    pytest.param(Finish("i1"), 100, id="finished"),
    pytest.param(Fail("i1"), 100, id="failed"),
    pytest.param(Recover(), _TTL, id="lost"),
    pytest.param(Recover(), 1_100, id="timed-out"),
]


@pytest.mark.parametrize(("end", "after_ms"), _ENDS)
def test_a_key_whose_run_has_ended_starts_a_new_run(
    end: Finish | Fail | Recover, after_ms: int
) -> None:
    conversation = _conversation()
    conversation.do(StartServerRun("report", max_seconds=1, key="r1"))
    conversation.do(end, after_ms=after_ms)
    assert conversation.turns["i1"].status != "running"

    plan = conversation.do(StartServerRun("report", key="r1"))

    assert plan.result == Accepted("i2", "running")


@pytest.mark.parametrize(("end", "after_ms"), _ENDS)
def test_a_held_run_that_starts_when_its_key_ends_takes_no_more_merges(
    end: Finish | Fail | Recover, after_ms: int
) -> None:
    conversation = _conversation()
    conversation.do(StartServerRun("report", max_seconds=1, key="r1"))
    conversation.do(StartServerRun("report", {"n": 1}, key="r1"))
    conversation.do(end, after_ms=after_ms)
    assert conversation.turns["i2"].status == "running"

    plan = conversation.do(StartServerRun("report", {"n": 2}, key="r1"))

    assert plan.result == Accepted("i3", "queued")
    assert conversation.turns["i2"].args == {"n": 1}


def test_archive_cancels_a_held_keyed_run_and_refuses_its_key() -> None:
    conversation = _running()
    conversation.do(StartServerRun("report", key="r1"))

    archived = conversation.do(Archive())

    assert archived.forget == ("i3",)
    assert "i3" not in conversation.turns
    assert archived.state.queue == ()
    plan = conversation.do(StartServerRun("report", key="r1"))
    assert plan.result == Refused("conversation_archived")


def test_a_client_cannot_cancel_a_held_keyed_run() -> None:
    conversation = _running()
    conversation.do(StartServerRun("report", key="r1"))

    assert conversation.do(Cancel("i3")).result == Refused("turn_not_found")
    assert conversation.do(StartServerRun("report", key="r1")).result == Accepted(
        "i3", "queued", created=False
    )


def test_a_key_has_at_most_one_running_and_one_held_server_run() -> None:
    conversation = _conversation()

    plans = [conversation.do(StartServerRun("report", key="r1")) for _ in range(3)]

    assert [plan.result for plan in plans] == [
        Accepted("i1", "running"),
        Accepted("i2", "queued"),
        Accepted("i2", "queued", created=False),
    ]


def test_server_runs_merge_only_with_the_same_job_and_key() -> None:
    conversation = _running()

    plans = [
        conversation.do(StartServerRun(job, key=key))
        for job, key in (
            ("report", None),
            ("report", None),
            ("report", "r1"),
            ("digest", "r1"),
            ("report", "r2"),
        )
    ]

    assert [plan.result for plan in plans] == [
        Accepted(f"i{n}", "queued") for n in range(3, 8)
    ]


def test_a_merged_request_needs_no_room_under_the_bound() -> None:
    conversation = _conversation(Settings(server_runs_max=1))
    conversation.do(_text("k1"))
    conversation.do(StartServerRun("report", key="r1"))

    plan = conversation.do(StartServerRun("report", {"n": 2}, key="r1"))

    assert plan.result == Accepted("i3", "queued", created=False)
    assert conversation.do(StartServerRun("report")).result == Refused(
        "server_runs_full"
    )


def test_a_withdrawn_server_run_leaves_the_queue_and_writes_nothing() -> None:
    # CONTRACT.md §5.1 rule 8.
    conversation = _running()
    conversation.do(StartServerRun("report", key="r2"))
    conversation.do(StartServerRun("report", {"n": 1}, key="r1"))
    conversation.do(StartServerRun("report", {"n": 3}, key="r3"))
    conversation.do(_text("k2"))
    before, withdrawn = conversation.state, conversation.turns["i4"]

    plan = conversation.do(WithdrawServerRun("report", "r1"))

    assert plan.result == Cancelled("cancelled")
    assert (plan.append, plan.last_active_at) == ((), None)
    assert (plan.dispatch, plan.stop) == (None, None)
    kept = (
        QueueEntry("i3", "server"),
        QueueEntry("i5", "server"),
        QueueEntry("i6", "text"),
    )
    assert plan.state == replace(before, queue=kept)
    assert (plan.turns, plan.forget) == ((), (withdrawn.turn_id,))
    started = [conversation.do(Finish(turn)) for turn in ("i1", "i3", "i5")]
    assert [plan.dispatch for plan in started] == ["i3", "i5", "i6"]
    assert conversation.turns["i5"].args == {"n": 3}


# Nothing held for the job and key.
_NOTHING_HELD = [
    pytest.param([], id="nothing-at-all"),
    pytest.param([StartServerRun("report", key="r1")], id="running"),
    pytest.param([_text("k1"), StartServerRun("digest", key="r1")], id="another-job"),
    pytest.param([_text("k1"), StartServerRun("report", key="r2")], id="another-key"),
    pytest.param([_text("k1"), StartServerRun("report")], id="no-key"),
    pytest.param(
        [_text("k1"), StartServerRun("report", key="r1"), Archive()], id="archived"
    ),
]


@pytest.mark.parametrize("before", _NOTHING_HELD)
def test_a_withdraw_with_nothing_held_does_nothing(before: list[Command]) -> None:
    conversation = _conversation()
    for cmd in before:
        conversation.do(cmd)
    state, turns = conversation.state, dict(conversation.turns)

    plan = conversation.do(WithdrawServerRun("report", "r1"))

    assert plan.result == Done()
    assert (plan.append, plan.state, conversation.turns) == ((), state, turns)


def test_a_withdraw_comes_before_the_recovery_that_is_due() -> None:
    # Recovery starts the run behind the withdrawn one (§5.3 rule 11).
    conversation = _running()
    conversation.do(StartServerRun("report", key="r1"))
    conversation.do(StartServerRun("report", {"n": 2}, key="r2"))
    conversation.do(_text("k2"))

    plan = conversation.do(WithdrawServerRun("report", "r1"), after_ms=_TTL)

    assert conversation.events(plan) == ["RUN_ERROR turn_lost", "RUN_STARTED i4"]
    assert (plan.result, plan.dispatch) == (Cancelled("cancelled"), "i4")
    assert plan.state.queue == (QueueEntry("i5", "text"),)
    assert "i3" not in conversation.turns
    assert conversation.turns["i4"].args == {"n": 2}
    assert conversation.state_in_log() == conversation.state_from_log()


def test_a_withdraw_with_nothing_held_still_writes_the_recovery_that_is_due() -> None:
    conversation = _running()

    plan = conversation.do(WithdrawServerRun("report", "r1"), after_ms=_TTL)

    assert conversation.events(plan) == ["RUN_ERROR turn_lost"]
    assert plan.result == Done()


def test_a_withdrawn_key_starts_a_new_run_and_frees_its_room() -> None:
    conversation = _conversation(Settings(server_runs_max=1))
    conversation.do(_text("k1"))
    conversation.do(StartServerRun("report", {"n": 1}, key="r1"))
    conversation.do(WithdrawServerRun("report", "r1"))

    plan = conversation.do(StartServerRun("report", {"n": 2}, key="r1"))

    assert plan.result == Accepted("i4", "queued")
    assert "i3" not in conversation.turns
    assert conversation.turns["i4"].args == {"n": 2}


def test_a_server_run_beyond_the_bound_is_refused() -> None:
    conversation = _conversation(Settings(server_runs_max=1))
    conversation.do(_text("k1"))
    # A waiting user turn does not count.
    conversation.do(_text("k2"))
    held = conversation.do(StartServerRun("job"))

    plan = conversation.do(StartServerRun("job"))

    assert held.result == Accepted("i4", "queued")

    assert plan.result == Refused("server_runs_full")
    assert (plan.turns, plan.state) == ((), conversation.state)


def test_a_server_run_is_refused_on_an_archived_conversation() -> None:
    conversation = _conversation()
    conversation.do(Archive())

    plan = conversation.do(StartServerRun("job"))

    assert (plan.result, plan.append, plan.turns) == (
        Refused("conversation_archived"),
        (),
        (),
    )


def test_a_server_run_request_writes_the_recovery_that_is_due() -> None:
    conversation = _running()

    plan = conversation.do(StartServerRun("job"), after_ms=_TTL)

    assert plan.result == Accepted("i3", "running")
    assert _wrote(conversation, plan) == ["RUN_ERROR turn_lost", "RUN_STARTED i3"]


def test_a_crashed_handler_ends_its_turn_as_failed() -> None:
    conversation = _running()
    conversation.do(Emit("i1", (MessageStart(),)))

    plan = conversation.do(Fail("i1"))

    assert _wrote(conversation, plan) == ["TEXT_MESSAGE_END", "RUN_ERROR turn_failed"]
    assert _payload(plan, 1)["message"] == "Something went wrong. Please try again."
    assert _payload(plan, 1)["metadata"] == {"tack-kit": {"retryable": True}}
    assert (plan.result, plan.stop) == (Done(), None)
    assert conversation.turns["i1"].status == "failed"


@pytest.mark.parametrize(
    ("retryable", "metadata"),
    [
        (False, {"tack-kit": {"retryable": False}}),
        (True, {"tack-kit": {"retryable": True}}),
        (None, None),
    ],
)
def test_an_app_ends_its_turn_with_its_own_error(
    retryable: bool | None, metadata: dict[str, Any] | None
) -> None:
    conversation = _running()

    plan = conversation.do(
        Fail("i1", AppError("quota_exceeded", "No quota.", retryable))
    )

    error = _payload(plan, 0)
    assert (error["code"], error["message"]) == ("quota_exceeded", "No quota.")
    assert error.get("metadata") == metadata


@pytest.mark.parametrize(
    "error",
    [
        AppError("turn_lost", "The app says lost.", False),
        AppError("turn_timeout", "The app says late.", False),
        AppError("turn_failed", "The app says failed.", False),
        AppError("Not A Code", "Bad code."),
        AppError("quota_exceeded", ""),
        AppError("quota_exceeded", "m" * 70_000),
    ],
)
def test_an_app_error_the_contract_refuses_is_written_as_turn_failed(
    error: AppError,
) -> None:
    conversation = _running()

    plan = conversation.do(Fail("i1", error))

    assert _wrote(conversation, plan) == ["RUN_ERROR turn_failed"]
    assert _payload(plan, 0)["message"] == "Something went wrong. Please try again."
    assert _payload(plan, 0)["metadata"] == {"tack-kit": {"retryable": True}}


def test_one_emit_is_one_append_and_reports_the_ids_it_minted() -> None:
    conversation = _running()
    ops = (
        MessageStart(),
        Delta("Hi"),
        ToolStart("Reading", in_message=True),
        ToolStart("Searching"),
        MessageEnd(),
        CardOpen("confirm", _ACTIONS, {"n": 1}),
    )

    plan = conversation.do(Emit("i1", ops))

    assert plan.result == Emitted(("i3", "i4", "i5", "i6"))
    assert [record.seq for record in plan.append] == [5, 6, 7, 8, 9, 10]
    assert _payload(plan, 1) | {"timestamp": 0} == {
        "type": "TEXT_MESSAGE_CONTENT",
        "timestamp": 0,
        "messageId": "i3",
        "delta": "Hi",
    }
    assert _payload(plan, 2)["parentMessageId"] == "i3"
    assert "parentMessageId" not in _payload(plan, 3)
    assert (plan.state.message, plan.state.tools) == (None, ("i4", "i5"))
    assert plan.state.open_cards == {"confirm": "i6"}
    assert [(row.card_id, row.kind, row.state) for row in plan.cards] == [
        ("i6", "confirm", "open")
    ]
    ended = conversation.do(Emit("i1", (ToolEnd("i5"),)))
    assert (ended.result, ended.state.tools) == (Emitted(()), ("i4",))
    assert _payload(ended, 1)["messageId"] == "i7"


def test_a_second_card_of_a_kind_in_one_emit_expires_the_first() -> None:
    conversation = _running()
    ops = (CardOpen("confirm", _ACTIONS, {"n": 1}), CardOpen("confirm", _ACTIONS, {}))

    plan = conversation.do(Emit("i1", ops))

    assert [_payload(plan, n)["content"]["state"] for n in range(3)] == [
        "open",
        "expired",
        "open",
    ]
    assert {row.card_id: row.state for row in plan.cards} == {
        "i3": "expired",
        "i4": "open",
    }


@pytest.mark.parametrize(
    ("ops", "rule"),
    [
        ((Delta("Hi"),), "message_not_open"),
        ((MessageEnd(),), "message_not_open"),
        ((ToolStart("Reading", in_message=True),), "message_not_open"),
        ((MessageStart(), MessageEnd(), Delta("Hi")), "message_not_open"),
        ((ToolEnd("i9"),), "tool_not_open"),
        ((MessageStart(), AppEvent("acme.note", {})), "inside_message"),
        ((MessageStart(), CardOpen("confirm", _ACTIONS, {})), "inside_message"),
        (
            (
                AppEvent(
                    "tack-kit.turn_dequeued", {"turnId": "i1", "reason": "cancelled"}
                ),
            ),
            "reserved_name",
        ),
        ((MessageStart(), Delta("a" * 70_000)), "record_size"),
    ],
)
def test_output_the_contract_forbids_is_refused_whole(
    ops: tuple[MessageStart, ...], rule: str
) -> None:
    conversation = _running()

    with pytest.raises(LogViolationError) as refused:
        conversation.do(Emit("i1", ops))

    assert refused.value.rule == rule
    assert conversation.state.last_seq == 4


def test_a_record_may_be_as_large_as_the_limit() -> None:
    conversation = _running()
    conversation.do(Emit("i1", (MessageStart(),)))
    plan = conversation.do(Emit("i1", (Delta("a"),)))
    room = 65_536 - len(record_json(plan.append[0].seq, plan.append[0].data))

    assert conversation.do(Emit("i1", (Delta("a" * (room + 1)),))).append != ()
    with pytest.raises(LogViolationError, match="record_size"):
        conversation.do(Emit("i1", (Delta("a" * (room + 2)),)))


def test_a_value_the_wire_models_refuse_is_not_written() -> None:
    conversation = _running()

    with pytest.raises(ValidationError):
        conversation.do(Emit("i1", (CardOpen("tack-kit.confirm", _ACTIONS, {}),)))
    with pytest.raises(ValidationError):
        conversation.do(Emit("i1", (ToolStart("x" * 121),)))
    not_json: Any = object()
    with pytest.raises(ValidationError):
        conversation.do(Emit("i1", (AppEvent("acme.note", not_json),)))


def test_an_app_error_is_written_while_it_fits_a_record_at_any_seq() -> None:
    conversation = _running()
    plan = conversation.do(Fail("i1", AppError("quota_exceeded", "m")))
    # Bytes left after a one-character message.
    room = 65_536 - len(record_json(MAX_SAFE_INTEGER, plan.append[0].data))

    for message, code in [
        ("m" * (room + 1), "quota_exceeded"),
        ("m" * (room + 2), "turn_failed"),
    ]:
        conversation = _running()
        plan = conversation.do(Fail("i1", AppError("quota_exceeded", message)))

        assert _payload(plan, 0)["code"] == code


# The longest id is neither last nor last in sort order.
_UNEVEN_ACTIONS = (
    CardAction(id="zz", label="Z", role="primary"),
    CardAction(id="aaaa", label="A", role="secondary"),
    CardAction(id="b", label="B", role="dismiss"),
)


def _padded_card(pad: int) -> Emit:
    return Emit("i1", (CardOpen("confirm", _UNEVEN_ACTIONS, {"pad": "p" * pad}),))


def _card_room() -> int:
    # The longest `pad` the kernel accepts, found by search.
    low, high = 0, 65_536
    while low < high:
        pad = (low + high + 1) // 2
        try:
            _running().do(_padded_card(pad))
        except LogViolationError:
            high = pad - 1
        else:
            low = pad
    return low


def test_a_card_that_fills_a_record_is_refused() -> None:
    # Its final snapshot would not fit (§5.6 rules 20 and 21).
    conversation = _running()
    plan = conversation.do(_padded_card(0))
    room = 65_536 - len(record_json(plan.append[0].seq, plan.append[0].data))

    with pytest.raises(LogViolationError) as refused:
        _running().do(_padded_card(room))

    assert refused.value.rule == "card_size"


def test_the_largest_card_can_still_be_answered() -> None:
    conversation = _running()
    conversation.do(_padded_card(_card_room()))
    conversation.do(Finish("i1"))
    info = CardSource(max_seconds=600, client_turn_id="k2", card_id="i3", action="aaaa")
    # U+0001 takes six bytes in compact JSON (§2.5).
    summary = chr(1) * 500

    plan = conversation.do(Accept(CALLER, info, meaning_hash="k2", summary=summary))

    assert plan.result == Accepted("i4", "running")
    assert conversation.cards["i3"].state == "answered"
    # The answered snapshot fills a record exactly.
    assert len(record_json(MAX_SAFE_INTEGER, plan.append[1].data)) == 65_536


def test_the_largest_card_can_still_be_expired() -> None:
    conversation = _running()
    conversation.do(_padded_card(_card_room()))

    plan = conversation.do(_padded_card(0))

    assert {row.card_id: row.state for row in plan.cards} == {
        "i3": "expired",
        "i4": "open",
    }


def test_an_app_event_value_is_at_most_16_384_bytes() -> None:
    # 11 bytes surround the string (§2.5).
    conversation = _running()
    fits = AppEvent("acme.note", {"blob": "x" * 16_373})
    too_long = AppEvent("acme.note", {"blob": "x" * 16_374})

    assert conversation.do(Emit("i1", (fits,))).result == Emitted(())
    with pytest.raises(LogViolationError) as refused:
        conversation.do(Emit("i1", (too_long,)))

    assert refused.value.rule == "custom_size"


def _steered(conversation: Conversation) -> Conversation:
    # i1 runs with text turn i3 steered into it; intent i4 waits.
    conversation.do(_text("k2", "Shorter."))
    conversation.do(_intent("k3"))
    conversation.do(Steer("i1"))
    return conversation


def test_a_handler_takes_the_queued_text_turns_at_the_head() -> None:
    conversation = _running()
    conversation.do(replace(_text("k2", "Shorter."), page_context={"url": "/a"}))
    conversation.do(_text("k3", "In French."))
    conversation.do(_intent("k4"))
    conversation.do(_text("k5"))
    before = conversation.state

    plan = conversation.do(Steer("i1"))

    assert plan.result == Steered(
        (
            SteeredTurn("i3", "Shorter.", {"url": "/a"}),
            SteeredTurn("i4", "In French.", None),
        )
    )
    message = ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"]
    notice = "CUSTOM tack-kit.turn_dequeued"
    assert conversation.events(plan) == [notice, *message, notice, *message]
    assert _payload(plan, 0)["value"] == {
        "turnId": "i3",
        "reason": "steered",
        "messageId": "i7",
    }
    assert _payload(plan, 1)["role"] == "user"
    assert [_payload(plan, n)["delta"] for n in (2, 6)] == ["Shorter.", "In French."]
    assert _payload(plan, 4)["value"]["messageId"] == "i8"
    assert _payload(plan, 5)["messageId"] == "i8"
    assert before.run is not None
    assert plan.state == replace(
        before,
        last_ts=EPOCH + 600,
        last_seq=before.last_seq + 8,
        run=replace(
            before.run, lease_expires_ms=EPOCH + 600 + _TTL, steered=("i3", "i4")
        ),
        queue=(QueueEntry("i5", "intent"), QueueEntry("i6", "text")),
    )
    rows = {row.turn_id: row for row in plan.turns}
    assert rows == {
        "i3": replace(conversation.turns["i3"], status="running", page_context=None),
        "i4": replace(conversation.turns["i4"], status="running"),
    }
    assert rows["i3"].text == "Shorter."
    assert (plan.dispatch, plan.stop, plan.urge) == (None, None, None)
    assert conversation.state_in_log() == conversation.state_from_log()


_NOTHING_TO_TAKE = [
    pytest.param([], id="empty-queue"),
    pytest.param([_intent("k2"), _text("k3")], id="intent-at-head"),
    pytest.param([StartServerRun("sync"), _text("k3")], id="server-run-at-head"),
]


@pytest.mark.parametrize("queued", _NOTHING_TO_TAKE)
def test_steering_stops_at_the_first_turn_that_is_not_text(
    queued: list[Command],
) -> None:
    conversation = _running()
    for cmd in queued:
        conversation.do(cmd)
    queue = conversation.state.queue

    plan = conversation.do(Steer("i1"))

    assert (plan.result, plan.append) == (Steered(()), ())
    assert plan.state.queue == queue
    assert plan.state.run is not None
    assert plan.state.run.steered == ()


@pytest.mark.parametrize("queued", [[], [_text("k2")]], ids=["empty", "waiting"])
def test_a_handler_cannot_steer_inside_its_own_message(queued: list[Command]) -> None:
    conversation = _running()
    for cmd in queued:
        conversation.do(cmd)
    conversation.do(Emit("i1", (MessageStart(),)))

    with pytest.raises(LogViolationError) as error:
        conversation.do(Steer("i1"))

    assert error.value.rule == "steered"


def test_a_fenced_handler_steers_nothing() -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_text("k3"))
    conversation.do(Finish("i1"))

    plan = conversation.do(Steer("i1"))

    assert (plan.result, plan.append) == (Fenced(), ())
    assert plan.state.queue == (QueueEntry("i4", "text"),)


_RUN_ENDS = [
    pytest.param(Finish("i1"), 100, "succeeded", id="finish"),
    pytest.param(Fail("i1"), 100, "failed", id="fail"),
    pytest.param(Cancel("i1"), 100, "cancelled", id="cancel"),
    pytest.param(Recover(), _TTL, "failed", id="recovery"),
    pytest.param(Archive(), 100, "cancelled", id="archive"),
]


@pytest.mark.parametrize(("end", "after_ms", "status"), _RUN_ENDS)
def test_a_steered_turn_ends_with_the_run_it_joined(
    end: Command, after_ms: int, status: TurnStatus
) -> None:
    conversation = _steered(_running())
    assert conversation.turns["i3"].status == "running"

    conversation.do(end, after_ms=after_ms)

    assert conversation.turns["i1"].status == status
    assert conversation.turns["i3"].status == status


def test_cancelling_a_steered_turn_cancels_the_run_it_joined() -> None:
    conversation = _steered(_running())

    plan = conversation.do(Cancel("i3"))

    assert plan.result == Cancelled("cancelled")
    # The queued turn waits in a paused queue (§5.1 rule 6).
    assert conversation.events(plan) == ["RUN_FINISHED cancelled i1"]
    assert (plan.stop, plan.dispatch) == ("i1", None)
    statuses = [conversation.turns[t].status for t in ("i1", "i3", "i4")]
    assert statuses == ["cancelled", "cancelled", "queued"]
    assert plan.state.paused


def test_a_turn_steered_into_a_server_run_cannot_be_cancelled() -> None:
    # Server run i1 runs with text turn i2 steered into it.
    conversation = _conversation()
    conversation.do(StartServerRun("digest"))
    conversation.do(_text("k1"))
    conversation.do(Steer("i1"))

    plan = conversation.do(Cancel("i2"))

    assert (plan.result, plan.append) == (Refused("turn_not_cancellable"), ())
    assert conversation.turns["i2"].status == "running"


_SENT_NOW = "CUSTOM tack-kit.turn_sent_now"
_USER_TEXT = ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"]
_JOIN = ["CUSTOM tack-kit.turn_dequeued", *_USER_TEXT]


def _sent(*turns: tuple[str, Source]) -> tuple[QueueEntry, ...]:
    return tuple(QueueEntry(turn_id, source, sent=True) for turn_id, source in turns)


@pytest.mark.parametrize("server", [False, True], ids=["user-run", "server-run"])
def test_send_now_records_the_turns_and_asks_a_steering_handler(
    server: bool,
) -> None:
    conversation = _conversation()
    conversation.do(StartServerRun("digest") if server else _text("k1"))
    conversation.do(_text("k2", "First."))
    conversation.do(_text("k3", "Second."))
    first, target = (entry.turn_id for entry in conversation.state.queue)

    plan = conversation.do(SendNow(target, steers=True))

    assert plan.result == SentNow("queued")
    assert conversation.events(plan) == [_SENT_NOW]
    assert _payload(plan, 0)["value"] == {"turnId": target}
    assert plan.turns == ()
    assert plan.state.queue == _sent((first, "text"), (target, "text"))
    assert (plan.urge, plan.stop, plan.dispatch) == ("i1", None, None)
    assert conversation.state_in_log() == conversation.state_from_log()
    taken = conversation.do(Steer("i1")).result
    assert isinstance(taken, Steered)
    assert [turn.turn_id for turn in taken.turns] == [first, target]


def test_send_now_cancels_the_open_user_run_and_starts_the_sent_turns_together() -> (
    None
):
    conversation = _running()
    conversation.do(_text("k2", "First."))
    conversation.do(
        Accept(
            CALLER,
            TextSource(client_turn_id="k3", max_seconds=600),
            meaning_hash="k3",
            text="Second.",
            page_context={"url": "/b"},
        )
    )
    conversation.do(_intent("k4"))
    conversation.do(_text("k5", "Later."))

    plan = conversation.do(SendNow("i4"))

    assert plan.result == SentNow("running")
    assert conversation.events(plan) == [
        _SENT_NOW,
        "RUN_FINISHED cancelled i1",
        "RUN_STARTED i3",
        *_USER_TEXT,
        *_JOIN,
    ]
    assert (plan.stop, plan.dispatch, plan.urge) == ("i1", "i3", None)
    # Handed over once (§2.9 rule 10).
    assert plan.joined == (SteeredTurn("i4", "Second.", {"url": "/b"}),)
    assert conversation.turns["i4"].page_context is None
    statuses = [conversation.turns[t].status for t in ("i1", "i3", "i4", "i5", "i6")]
    assert statuses == ["cancelled", "running", "running", "queued", "queued"]
    assert plan.state.queue == (QueueEntry("i5", "intent"), QueueEntry("i6", "text"))
    assert conversation.state_in_log() == conversation.state_from_log()


@pytest.mark.parametrize(
    ("target", "result"),
    [
        ("i4", Refused("turn_not_sendable")),
        ("x9", Refused("turn_not_found")),
    ],
    ids=["not-sendable", "unknown"],
)
def test_a_refused_send_now_still_writes_the_recovery_that_is_due(
    target: str, result: object
) -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_intent("k3"))

    plan = conversation.do(SendNow(target), after_ms=_TTL)

    assert plan.result == result
    assert conversation.events(plan)[:2] == ["RUN_ERROR turn_lost", "RUN_STARTED i3"]


@pytest.mark.parametrize("target", ["i6", "i7"], ids=["a-card-answer", "behind-one"])
def test_send_now_refuses_a_queued_card_answer_and_the_text_turns_behind_it(
    target: str,
) -> None:
    # Card i3 is open; i4 runs; answer i6 and text turn i7 wait.
    conversation = _with_open_card()
    conversation.do(_text("k2"))
    conversation.do(_answer("k3", "i3"))
    conversation.do(_text("k4"))

    plan = conversation.do(SendNow(target))

    assert (plan.result, plan.append) == (Refused("turn_not_sendable"), ())


@pytest.mark.parametrize(
    "target", ["i4", "i5"], ids=["an-intent", "a-text-turn-behind-an-intent"]
)
def test_send_now_refuses_a_turn_that_cannot_go_out_with_the_turns_ahead(
    target: str,
) -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_intent("k3"))
    conversation.do(_text("k4"))
    state = conversation.state

    plan = conversation.do(SendNow(target, steers=True))

    assert (plan.result, plan.append, plan.urge) == (
        Refused("turn_not_sendable"),
        (),
        None,
    )
    assert plan.state == replace(state, last_ts=plan.state.last_ts)


def test_sent_turns_wait_for_a_server_run_and_start_together_when_it_ends() -> None:
    conversation = _conversation()
    conversation.do(StartServerRun("sync"))
    conversation.do(_text("k2", "First."))
    conversation.do(_text("k3", "Second."))

    plan = conversation.do(SendNow("i3"))

    assert (plan.result, plan.urge, plan.stop) == (SentNow("queued"), None, None)
    assert conversation.events(plan) == [_SENT_NOW]
    assert conversation.state_in_log() == conversation.state_from_log()
    ended = conversation.do(Finish("i1"))
    assert conversation.events(ended) == [
        "RUN_FINISHED success i1",
        "RUN_STARTED i2",
        *_USER_TEXT,
        *_JOIN,
    ]
    assert (ended.dispatch, ended.joined) == (
        "i2",
        (SteeredTurn("i3", "Second.", None),),
    )


def test_sent_turns_start_ahead_of_held_server_runs() -> None:
    # A held server run at the head stops a steering handler (§5.2).
    conversation = _running()
    conversation.do(StartServerRun("sync"))
    conversation.do(_text("k2"))
    conversation.do(StartServerRun("report"))
    conversation.do(_text("k3"))

    plan = conversation.do(SendNow("i6", steers=True))

    assert plan.result == SentNow("running")
    assert conversation.events(plan)[:3] == [
        _SENT_NOW,
        "RUN_FINISHED cancelled i1",
        "RUN_STARTED i4",
    ]
    assert (plan.urge, plan.dispatch) == (None, "i4")
    assert [turn.turn_id for turn in plan.joined] == ["i6"]
    assert plan.state.queue == (QueueEntry("i3", "server"), QueueEntry("i5", "server"))
    assert conversation.do(Finish("i4")).dispatch == "i3"


@pytest.mark.parametrize("server", [False, True], ids=["user-run", "server-run"])
def test_a_held_server_run_among_the_sent_turns_keeps_them_from_a_steering_handler(
    server: bool,
) -> None:
    # The handler would stop at held run i4 and leave i5 behind (§5.2).
    conversation = _conversation()
    conversation.do(StartServerRun("digest") if server else _text("k1"))
    first = conversation.do(_text("k2")).result
    assert isinstance(first, Accepted)
    conversation.do(StartServerRun("sync"))
    last = conversation.do(_text("k3")).result
    assert isinstance(last, Accepted)

    plan = conversation.do(SendNow(last.turn_id, steers=True))

    assert plan.urge is None
    if server:
        assert (plan.result, plan.dispatch) == (SentNow("queued"), None)
    else:
        assert (plan.result, plan.dispatch) == (SentNow("running"), first.turn_id)
        assert [turn.turn_id for turn in plan.joined] == [last.turn_id]


def test_sent_turns_a_steering_handler_left_start_together_when_its_run_ends() -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_text("k3"))
    conversation.do(SendNow("i4", steers=True))

    plan = conversation.do(Finish("i1"))

    assert conversation.events(plan) == [
        "RUN_FINISHED success i1",
        "RUN_STARTED i3",
        *_USER_TEXT,
        *_JOIN,
    ]
    assert plan.dispatch == "i3"
    assert [turn.turn_id for turn in plan.joined] == ["i4"]


def test_a_dequeued_sent_turn_leaves_the_others_sent() -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_text("k3"))
    conversation.do(SendNow("i4", steers=True))

    plan = conversation.do(Cancel("i3"))

    assert plan.state.queue == _sent(("i4", "text"))
    assert conversation.state_in_log() == conversation.state_from_log()


# The same request twice, as after a lost response (§7.5).
_REPEATS = [
    pytest.param(_text("k1"), False, None, "running", None, id="cancel"),
    pytest.param(_text("k1"), True, None, "queued", "i1", id="steering-handler"),
    pytest.param(StartServerRun("sync"), False, None, "queued", None, id="server-run"),
    pytest.param(
        _text("k1"), True, Finish("i1"), "running", None, id="run-ended-between"
    ),
]


@pytest.mark.parametrize(("first", "steers", "between", "status", "urge"), _REPEATS)
def test_a_repeated_send_now_never_cancels_a_run(
    first: Command,
    steers: bool,
    between: Command | None,
    status: TurnStatus,
    urge: str | None,
) -> None:
    conversation = _conversation()
    conversation.do(first)
    conversation.do(_text("k2"))
    conversation.do(_text("k3"))
    target = conversation.state.queue[-1].turn_id
    conversation.do(SendNow(target, steers=steers))
    if between is not None:
        conversation.do(between)
    state, turns = conversation.state, dict(conversation.turns)

    plan = conversation.do(SendNow(target, steers=steers))

    assert plan.result == SentNow(status)
    assert (plan.append, plan.turns, plan.stop) == ((), (), None)
    assert plan.urge == urge
    assert plan.state == replace(state, last_ts=plan.state.last_ts)
    assert conversation.turns == turns


def _sent_and_started() -> Conversation:
    # i3 is sent now, so i1 ends and i3 runs.
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(SendNow("i3"))
    return conversation


_STATUS_ONLY = [
    pytest.param(_running, "i1", SentNow("running"), id="running"),
    pytest.param(lambda: _steered(_running()), "i3", SentNow("running"), id="steered"),
    pytest.param(_sent_and_started, "i3", SentNow("running"), id="started-already"),
    pytest.param(_with_open_card, "i1", SentNow("succeeded"), id="ended"),
    pytest.param(_running, "x9", Refused("turn_not_found"), id="unknown"),
]


@pytest.mark.parametrize(("build", "turn_id", "result"), _STATUS_ONLY)
def test_send_now_of_a_turn_that_is_not_queued_returns_its_status(
    build: Any, turn_id: str, result: object
) -> None:
    conversation = build()
    state = conversation.state

    plan = conversation.do(SendNow(turn_id, steers=True))

    assert plan.result == result
    assert (plan.append, plan.turns, plan.urge) == ((), (), None)
    assert plan.state == replace(state, last_ts=plan.state.last_ts)


def test_a_held_server_run_is_unknown_to_send_now() -> None:
    conversation = _running()
    conversation.do(StartServerRun("sync"))
    conversation.do(_text("k2"))
    state = conversation.state

    plan = conversation.do(SendNow("i3"))

    assert (plan.result, plan.append, plan.state) == (
        Refused("turn_not_found"),
        (),
        state,
    )


def test_send_now_records_and_cancels_before_the_recovery_that_is_due() -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_text("k3"))

    plan = conversation.do(SendNow("i4"), after_ms=_TTL)

    assert conversation.events(plan)[:3] == [
        _SENT_NOW,
        "RUN_FINISHED cancelled i1",
        "RUN_STARTED i3",
    ]
    assert conversation.turns["i1"].status == "cancelled"
    assert plan.result == SentNow("running")


def test_send_now_asks_no_handler_whose_run_recovery_ends() -> None:
    conversation = _running()
    conversation.do(_text("k2"))
    conversation.do(_text("k3"))

    plan = conversation.do(SendNow("i4", steers=True), after_ms=_TTL)

    assert conversation.events(plan) == [
        _SENT_NOW,
        "RUN_ERROR turn_lost",
        "RUN_STARTED i3",
        *_USER_TEXT,
        *_JOIN,
    ]
    assert (plan.result, plan.urge, plan.dispatch) == (SentNow("running"), None, "i3")


@pytest.mark.parametrize("turn_id", ["i1", "i3"], ids=["running", "steered"])
def test_send_now_answers_the_status_after_the_recovery_it_writes(turn_id: str) -> None:
    conversation = _steered(_running())

    plan = conversation.do(SendNow(turn_id, steers=True), after_ms=_TTL)

    assert conversation.events(plan)[:2] == ["RUN_ERROR turn_lost", "RUN_STARTED i4"]
    assert plan.result == SentNow("failed")


def test_a_steered_turn_cancel_comes_before_the_recovery_that_is_due() -> None:
    conversation = _steered(_running())

    plan = conversation.do(Cancel("i3"), after_ms=_TTL)

    assert plan.result == Cancelled("cancelled")
    assert conversation.events(plan) == ["RUN_FINISHED cancelled i1"]


def test_a_refused_cancel_of_a_steered_turn_still_writes_the_recovery_that_is_due() -> (
    None
):
    conversation = _conversation()
    conversation.do(StartServerRun("digest"))
    conversation.do(_text("k1"))
    conversation.do(Steer("i1"))

    plan = conversation.do(Cancel("i2"), after_ms=_TTL)

    assert plan.result == Refused("turn_not_cancellable")
    assert conversation.events(plan) == ["RUN_ERROR turn_lost"]
    assert conversation.turns["i2"].status == "failed"


_STARTS_TEXT = ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"]


def _paused() -> Conversation:
    # i1 was cancelled while text turn i3 waits (§5.1 rule 6).
    conversation = _running()
    conversation.do(_text("k2", "Two"))
    plan = conversation.do(Cancel("i1"))
    assert conversation.events(plan) == ["RUN_FINISHED cancelled i1"]
    assert (plan.stop, plan.dispatch, plan.state.paused) == ("i1", None, True)
    return conversation


def test_a_stop_pauses_the_queue_until_the_next_turn_starts_it() -> None:
    conversation = _paused()

    plan = conversation.do(_text("k3", "Three"))

    assert plan.result == Accepted("i4", "queued")
    assert conversation.events(plan) == [
        "RUN_STARTED i3",
        *_STARTS_TEXT,
        "CUSTOM tack-kit.turn_queued",
    ]
    assert (plan.dispatch, plan.state.paused) == ("i3", False)
    assert plan.state.run is not None
    assert plan.state.run.lease_expires_ms > 0
    assert conversation.state_in_log() == conversation.state_from_log()


def test_nothing_starts_a_paused_queue_on_its_own() -> None:
    conversation = _paused()

    plan = conversation.do(Recover(), after_ms=_TTL * 3)

    assert (plan.append, plan.dispatch, plan.state.paused) == ((), None, True)
    assert conversation.turns["i3"].status == "queued"


def test_a_stop_with_only_held_server_runs_waiting_starts_the_next() -> None:
    conversation = _running()
    conversation.do(StartServerRun("digest"))

    plan = conversation.do(Cancel("i1"))

    assert conversation.events(plan) == ["RUN_FINISHED cancelled i1", "RUN_STARTED i3"]
    assert (plan.dispatch, plan.state.paused) == ("i3", False)


def test_a_paused_queue_starts_its_first_user_turn_ahead_of_held_server_runs() -> None:
    conversation = _running()
    conversation.do(StartServerRun("digest"))
    conversation.do(_text("k2", "Two"))
    conversation.do(Cancel("i1"))
    held = conversation.do(StartServerRun("other"))
    assert (held.result, held.append) == (Accepted("i5", "queued"), ())

    plan = conversation.do(_text("k3", "Three"))

    assert conversation.events(plan)[0] == "RUN_STARTED i4"
    finished = conversation.do(Finish("i4"))
    assert conversation.events(finished)[1] == "RUN_STARTED i3"


def test_removing_the_last_waiting_user_turn_starts_the_held_server_run() -> None:
    conversation = _running()
    conversation.do(StartServerRun("digest"))
    conversation.do(_text("k2", "Two"))
    conversation.do(Cancel("i1"))

    plan = conversation.do(Cancel("i4"))

    assert plan.result == Cancelled("cancelled")
    assert conversation.events(plan) == [
        "RUN_STARTED i5",
        "CUSTOM tack-kit.turn_dequeued",
        "RUN_FINISHED success i5",
        "RUN_STARTED i3",
    ]
    assert (plan.dispatch, plan.state.paused) == ("i3", False)
    assert conversation.turns["i5"].status == "succeeded"
    assert conversation.state_in_log() == conversation.state_from_log()


def test_removing_a_waiting_turn_keeps_the_queue_paused_while_others_wait() -> None:
    conversation = _paused()
    conversation.do(_text("k3", "Three"))
    conversation.do(Cancel("i3"))
    conversation.do(_text("k4", "Four"))

    plan = conversation.do(Cancel("i6"))

    assert conversation.events(plan) == ["CUSTOM tack-kit.turn_dequeued"]


def test_a_card_answer_accepted_while_paused_starts_the_queue_first() -> None:
    conversation = _with_open_card()
    conversation.do(_text("k2"))
    conversation.do(_text("k3", "Three"))
    conversation.do(Cancel("i4"))

    plan = conversation.do(_answer("k4", "i3"))

    assert plan.result == Accepted("i7", "queued")
    assert conversation.events(plan) == [
        "RUN_STARTED i6",
        *_STARTS_TEXT,
        "CUSTOM tack-kit.turn_queued",
        "ACTIVITY_SNAPSHOT",
    ]


def test_send_now_of_a_paused_queue_starts_the_sent_turns_together() -> None:
    conversation = _running()
    conversation.do(_text("k2", "Two"))
    conversation.do(_text("k3", "Three"))
    conversation.do(Cancel("i1"))

    plan = conversation.do(SendNow("i4"))

    assert plan.result == SentNow("running")
    assert conversation.events(plan) == [
        "RUN_STARTED i3",
        *_STARTS_TEXT,
        "CUSTOM tack-kit.turn_dequeued",
        *_STARTS_TEXT,
    ]
    assert (plan.dispatch, plan.state.paused) == ("i3", False)
    assert [turn.turn_id for turn in plan.joined] == ["i4"]
    assert conversation.state_in_log() == conversation.state_from_log()


def test_send_now_behind_a_paused_intent_is_refused() -> None:
    conversation = _running()
    conversation.do(_intent("k2"))
    conversation.do(_text("k3", "Three"))
    conversation.do(Cancel("i1"))

    plan = conversation.do(SendNow("i4"))

    assert (plan.result, plan.append) == (Refused("turn_not_sendable"), ())


def test_a_stop_starts_the_turns_sent_now_instead_of_pausing() -> None:
    conversation = _running()
    conversation.do(_text("k2", "Two"))
    conversation.do(SendNow("i3", steers=True))

    plan = conversation.do(Cancel("i1"))

    assert conversation.events(plan)[:2] == [
        "RUN_FINISHED cancelled i1",
        "RUN_STARTED i3",
    ]
    assert (plan.dispatch, plan.state.paused) == ("i3", False)


def test_a_full_paused_queue_takes_one_more_turn_as_it_starts_the_first() -> None:
    conversation = _running()
    for key in ("k2", "k3", "k4", "k5", "k6"):
        conversation.do(_text(key, "More"))
    conversation.do(Cancel("i1"))

    plan = conversation.do(_text("k7", "Last"))

    assert plan.result == Accepted("i8", "queued")
    assert conversation.events(plan)[0] == "RUN_STARTED i3"
    assert conversation.do(_text("k8", "Over")).result == Refused("turn_queue_full")
