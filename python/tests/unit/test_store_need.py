import pytest

from tack_kit.contract import (
    CardSource,
    IntentSource,
    RunInfo,
    ServerSource,
    TextSource,
)
from tack_kit.log.kernel import (
    Accept,
    Archive,
    Cancel,
    Command,
    Emit,
    Fail,
    Finish,
    Recover,
    Renew,
    SendNow,
    StartServerRun,
    Steer,
    WithdrawServerRun,
)
from tack_kit.log.state import TurnRow, TurnStatus
from tack_kit.store import Need
from tack_kit.store.base import is_active


def test_a_text_acceptance_needs_its_replay_key_and_its_callers_count() -> None:
    info = TextSource(client_turn_id="k1", max_seconds=60)

    assert Need.of(Accept("u1", info, meaning_hash="h", text="hi")) == Need(
        client_turn_id="k1", count_active_for="u1"
    )


def test_an_intent_acceptance_needs_the_same() -> None:
    info = IntentSource(client_turn_id="k2", intent="refresh", max_seconds=60)

    assert Need.of(Accept("u2", info, meaning_hash="h")) == Need(
        client_turn_id="k2", count_active_for="u2"
    )


def test_a_card_answer_also_needs_its_card() -> None:
    info = CardSource(client_turn_id="k3", card_id="c9", action="yes", max_seconds=60)

    assert Need.of(Accept("u1", info, meaning_hash="h")) == Need(
        card_ids=("c9",), client_turn_id="k3", count_active_for="u1"
    )


@pytest.mark.parametrize(
    "cmd",
    [
        Emit("t1", ()),
        Steer("t1"),
        Finish("t1"),
        Fail("t1"),
        Renew("t1"),
        Cancel("t1"),
        SendNow("t1"),
    ],
)
def test_a_command_on_a_turn_needs_that_turn(cmd: Command) -> None:
    assert Need.of(cmd) == Need(turn_ids=("t1",))


@pytest.mark.parametrize(
    "cmd",
    [Archive(), Recover(), StartServerRun("sync"), WithdrawServerRun("sync", "a")],
)
def test_a_conversation_command_needs_nothing_more(cmd: Command) -> None:
    assert Need.of(cmd) == Need()


@pytest.mark.parametrize(
    ("info", "status", "counts"),
    [
        (TextSource(client_turn_id="k1", max_seconds=600), "running", True),
        (TextSource(client_turn_id="k1", max_seconds=600), "queued", True),
        (TextSource(client_turn_id="k1", max_seconds=600), "completed", False),
        (ServerSource(max_seconds=600), "running", False),
        (ServerSource(max_seconds=600), "queued", False),
    ],
)
def test_only_a_callers_open_turn_counts_as_active(
    info: RunInfo, status: TurnStatus, counts: bool
) -> None:
    caller = None if isinstance(info, ServerSource) else "u1"
    row = TurnRow(turn_id="t1", info=info, status=status, caller_id=caller)

    assert is_active(row) is counts
