"""The store contract every backend keeps: one suite, run over each store."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from itertools import count

import pytest

from tack_kit.clock import ManualClock
from tack_kit.contract import (
    CardAction,
    CardSource,
    EventRecord,
    IntentSource,
    TextSource,
)
from tack_kit.log.guard import replay
from tack_kit.log.kernel import (
    Accept,
    Accepted,
    Archive,
    Cancel,
    CardOpen,
    Command,
    Delta,
    Emit,
    Emitted,
    Fail,
    Finish,
    MessageStart,
    Plan,
    Renew,
    StartServerRun,
    Steer,
    View,
    WithdrawServerRun,
    step,
)
from tack_kit.log.serialize import record_json
from tack_kit.log.state import ConversationState
from tack_kit.settings import Settings
from tack_kit.store import (
    ConversationNotFoundError,
    LocalNotifier,
    MemoryStore,
    Need,
    Store,
)

START = 1_764_000_000_000
SETTINGS = Settings()
ACTIONS = (
    CardAction(id="no", label="No", role="dismiss"),
    CardAction(id="yes", label="Yes", role="primary"),
)

StoreFactory = Callable[[ManualClock, LocalNotifier | None], Store]
STORES: dict[str, StoreFactory] = {
    "memory": lambda clock, notifier: MemoryStore(clock=clock, notifier=notifier),
}


@pytest.fixture(params=sorted(STORES))
def make(request: pytest.FixtureRequest) -> StoreFactory:
    return STORES[request.param]


class Driver:
    """Sends kernel commands through a store, as the service will."""

    def __init__(self, store: Store, clock: ManualClock) -> None:
        self.store = store
        self.clock = clock
        self._ids = (f"i{n:04}" for n in count(1))

    async def do(
        self, conversation_id: str, cmd: Command, need: Need | None = None
    ) -> Plan:
        def run(view: View, now_ms: int) -> Plan:
            return step(view, now_ms, cmd, lambda: next(self._ids), SETTINGS)

        return await self.store.transact(conversation_id, need or Need.of(cmd), run)


def text(key: str, caller: str = "u1") -> Accept:
    info = TextSource(client_turn_id=key, max_seconds=600)
    return Accept(caller, info, meaning_hash=f"{key}:hi", text="hi")


async def records(store: Store, conversation_id: str) -> list[EventRecord]:
    page = await store.read_log(conversation_id, after=0, limit=1_000_000)
    assert page is not None
    return [
        EventRecord.model_validate_json(record_json(r.seq, r.data))
        for r in page.records
    ]


# Conversations ----------------------------------------------------------------


async def test_a_new_conversation_starts_at_the_clock_with_an_empty_log(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)

    row = await store.create_conversation("u1", "main", {"page": 1})

    assert (row.caller_id, row.scope, row.context, row.title) == (
        "u1",
        "main",
        {"page": 1},
        None,
    )
    assert (row.created_at, row.last_active_at) == (START, START)
    assert row.state.last_ts == START
    assert (row.state.last_seq, row.state.archived, row.open_run_seq) == (
        0,
        False,
        None,
    )
    assert await store.get_conversation(row.id, "u1") == row


async def test_another_callers_conversation_is_absent(make: StoreFactory) -> None:
    store = make(ManualClock(START), None)
    row = await store.create_conversation("u1", "main", None)

    assert await store.get_conversation(row.id, "u2") is None
    assert await store.get_conversation("missing", "u1") is None
    assert await store.read_log("missing", after=0, limit=10) is None


async def test_conversation_ids_differ_and_grow(make: StoreFactory) -> None:
    store = make(ManualClock(START), None)

    ids = [(await store.create_conversation("u1", "main", None)).id for _ in range(50)]

    assert len(set(ids)) == 50
    assert ids == sorted(ids)


async def test_the_list_is_newest_first_then_greatest_id_and_pages_after_a_key(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    a = await store.create_conversation("u1", "main", None)
    b = await store.create_conversation("u1", "main", None)  # same ms, greater id
    clock.set(START + 10)
    c = await store.create_conversation("u1", "side", None)
    await store.create_conversation("u2", "main", None)
    clock.set(START + 20)
    await driver.do(a.id, text("k1"))  # a becomes the most recently active

    order = [
        r.id
        for r in await store.list_conversations(
            "u1", scope=None, archived=False, after=None, limit=10
        )
    ]
    page1 = await store.list_conversations(
        "u1", scope=None, archived=False, after=None, limit=2
    )
    last = page1[-1]
    page2 = await store.list_conversations(
        "u1", scope=None, archived=False, after=(last.last_active_at, last.id), limit=2
    )
    main = await store.list_conversations(
        "u1", scope="main", archived=False, after=None, limit=10
    )

    assert order == [a.id, c.id, b.id]
    assert [r.id for r in page1] == [a.id, c.id]
    assert [r.id for r in page2] == [b.id]
    assert [r.id for r in main] == [a.id, b.id]


async def test_the_list_holds_archived_conversations_only_when_asked(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    a = await store.create_conversation("u1", "main", None)
    b = await store.create_conversation("u1", "main", None)
    await Driver(store, clock).do(a.id, Archive())

    live = await store.list_conversations(
        "u1", scope=None, archived=False, after=None, limit=10
    )
    gone = await store.list_conversations(
        "u1", scope=None, archived=True, after=None, limit=10
    )

    assert [r.id for r in live] == [b.id]
    assert [r.id for r in gone] == [a.id]


async def test_current_is_the_most_recently_active_live_conversation(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    a = await store.create_conversation("u1", "main", None)
    b = await store.create_conversation("u1", "main", None)
    assert (await store.find_current("u1", "main")).id == b.id  # type: ignore[union-attr]

    clock.set(START + 5)
    await driver.do(a.id, text("k1"))
    assert (await store.find_current("u1", "main")).id == a.id  # type: ignore[union-attr]

    await driver.do(a.id, Archive())
    assert (await store.find_current("u1", "main")).id == b.id  # type: ignore[union-attr]
    assert await store.find_current("u1", "other") is None
    assert await store.find_current("u2", "main") is None


async def test_get_or_create_current_shares_one_conversation_between_racing_calls(
    make: StoreFactory,
) -> None:
    store = make(ManualClock(START), None)

    results = await asyncio.gather(
        *(store.get_or_create_current("u1", "main", {"n": n}) for n in range(20))
    )

    assert len({row.id for row, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    row, created = await store.get_or_create_current("u1", "main", {"n": 99})
    assert (row.id, created, row.context) == (
        results[0][0].id,
        False,
        results[0][0].context,
    )


async def test_a_title_changes_nothing_else(make: StoreFactory) -> None:
    store = make(ManualClock(START), None)
    row = await store.create_conversation("u1", "main", None)

    await store.set_title(row.id, "Trip plan")

    assert await store.get_conversation(row.id, "u1") == replace(row, title="Trip plan")


# Transactions -----------------------------------------------------------------


async def test_an_append_is_stored_with_the_state_rows_and_projections(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    row = await store.create_conversation("u1", "main", None)
    clock.set(START + 7)

    plan = await Driver(store, clock).do(row.id, text("k1"))

    after = await store.get_conversation(row.id, "u1")
    assert after is not None
    assert plan.result == Accepted("i0001", "running")
    assert after.state == plan.state
    assert (after.last_active_at, after.open_run_seq) == (START + 7, 1)
    assert [r.event.type for r in await records(store, row.id)] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
    ]
    turn = await store.get_turn(row.id, "i0001")
    assert turn is not None
    assert (turn.status, turn.caller_id, turn.text) == (
        "running",
        "u1",
        "hi",
    )


async def test_the_open_run_seq_follows_the_run(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    await driver.do(row.id, text("k1"))  # seq 1-4, run i0001
    await driver.do(row.id, text("k2"))  # queued: seq 5
    await driver.do(row.id, Finish("i0001"))  # RUN_FINISHED 6, next run starts at 7

    mid = await store.get_conversation(row.id, "u1")
    await driver.do(row.id, Finish("i0003"))
    end = await store.get_conversation(row.id, "u1")

    assert mid is not None
    assert end is not None
    assert mid.open_run_seq == 7
    assert end.open_run_seq is None


async def test_a_failing_step_writes_nothing(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    row = await store.create_conversation("u1", "main", None)

    def broken(view: View, now_ms: int) -> Plan:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await store.transact(row.id, Need(), broken)

    assert await store.get_conversation(row.id, "u1") == row
    assert (await records(store, row.id)) == []


async def test_a_plan_that_cannot_be_committed_writes_nothing(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)

    def inconsistent(view: View, now_ms: int) -> Plan:
        plan = step(view, now_ms, text("k1"), lambda: "t1", SETTINGS)
        assert plan.state.run is not None
        # The open run names a turn the append never started.
        return replace(
            plan,
            state=replace(plan.state, run=replace(plan.state.run, turn_id="ghost")),
        )

    with pytest.raises(AssertionError):
        await store.transact(row.id, Need.of(text("k1")), inconsistent)

    assert await store.get_conversation(row.id, "u1") == row
    assert await records(store, row.id) == []
    assert await store.get_turn(row.id, "t1") is None
    await driver.do(row.id, text("k1"))
    assert [r.seq for r in await records(store, row.id)] == [1, 2, 3, 4]


async def test_a_command_on_a_missing_conversation_is_refused(
    make: StoreFactory,
) -> None:
    store = make(ManualClock(START), None)
    row = await store.create_conversation("u1", "main", None)
    await store.purge_conversation(row.id)

    with pytest.raises(ConversationNotFoundError):
        await Driver(store, ManualClock(START)).do(row.id, text("k1"))
    assert await store.get_conversation(row.id, "u1") is None
    assert await store.get_turn(row.id, "i0001") is None


async def test_concurrent_appends_take_consecutive_seqs(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    await driver.do(row.id, text("k1"))
    await driver.do(row.id, Emit("i0001", (MessageStart(),)))

    await asyncio.gather(
        *(driver.do(row.id, Emit("i0001", (Delta(f"{n} "),))) for n in range(200))
    )

    log = await records(store, row.id)
    assert [r.seq for r in log] == list(range(1, len(log) + 1))
    assert len(log) == 4 + 1 + 200


async def test_the_step_sees_the_rows_the_kernel_needs(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    other = await store.create_conversation("u1", "main", None)
    finished = await store.create_conversation("u1", "main", None)
    running = turn_of(await driver.do(row.id, text("k1")))
    card = (
        await driver.do(row.id, Emit(running, (CardOpen("confirm", ACTIONS, {}),)))
    ).result
    waiting = turn_of(await driver.do(row.id, text("k2")))
    turn_of(await driver.do(other.id, text("k3")))  # runs in another conversation
    done = turn_of(await driver.do(finished.id, text("k4")))
    await driver.do(finished.id, Finish(done))
    seen: list[View] = []

    def look(view: View, now_ms: int) -> Plan:
        seen.append(view)
        return step(view, now_ms, Renew(running), lambda: "unused", SETTINGS)

    await store.transact(
        row.id,
        Need(
            turn_ids=(done, "nope"),
            card_ids=("nope",),
            client_turn_id="k1",
            count_active_for="u1",
        ),
        look,
    )

    view = seen[0]
    assert isinstance(card, Emitted)
    assert set(view.turns) == {
        running,
        waiting,
    }  # `done` belongs to another conversation
    assert set(view.cards) == {card.ids[0]}
    assert view.replayed is not None
    assert view.replayed.turn_id == running
    assert (
        view.active_turns == 3
    )  # running and waiting here, one in `other`; `done` ended
    assert view.state == (await store.get_conversation(row.id, "u1")).state  # type: ignore[union-attr]


def turn_of(plan: Plan) -> str:
    assert isinstance(plan.result, Accepted)
    return plan.result.turn_id


async def test_a_named_turn_and_card_are_loaded_even_when_closed(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    await driver.do(row.id, text("k1"))
    await driver.do(row.id, Emit("i0001", (CardOpen("confirm", ACTIONS, {}),)))
    await driver.do(
        row.id, Emit("i0001", (CardOpen("confirm", ACTIONS, {}),))
    )  # expires i0003
    await driver.do(row.id, Finish("i0001"))
    seen: list[View] = []

    def look(view: View, now_ms: int) -> Plan:
        seen.append(view)
        return step(view, now_ms, Cancel("i0001"), lambda: "unused", SETTINGS)

    await store.transact(row.id, Need(turn_ids=("i0001",), card_ids=("i0003",)), look)

    assert set(seen[0].turns) == {"i0001"}
    assert set(seen[0].cards) == {"i0003", "i0004"}
    assert seen[0].cards["i0003"].state == "expired"
    assert seen[0].replayed is None
    assert seen[0].active_turns == 0


def intent(key: str) -> Accept:
    info = IntentSource(client_turn_id=key, intent="summarize", max_seconds=600)
    return Accept("u1", info, meaning_hash=f"{key}:summarize")


@pytest.mark.parametrize("accept", [text, intent])
async def test_a_repeated_client_turn_id_replays_without_writing(
    make: StoreFactory, accept: Callable[[str], Accept]
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    await driver.do(row.id, accept("k1"))
    clock.set(START + 50)

    plan = await driver.do(row.id, accept("k1"))

    assert plan.result == Accepted("i0001", "running", created=False)
    assert plan.append == ()
    assert (await store.get_conversation(row.id, "u1")).last_active_at == START  # type: ignore[union-attr]


async def test_a_forgotten_server_run_leaves_no_row(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    await driver.do(row.id, text("k1"))
    held = await driver.do(row.id, StartServerRun("sync", key="a"))
    assert isinstance(held.result, Accepted)

    await driver.do(row.id, WithdrawServerRun("sync", "a"))

    assert await store.get_turn(row.id, held.result.turn_id) is None


async def test_status_rows_and_state_match_the_log_after_every_command(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)

    def fail_open(state: ConversationState) -> Command:
        assert state.run is not None
        return Fail(state.run.turn_id)

    script: list[Command | Callable[[ConversationState], Command]] = [
        text("k1"),
        text("k2"),
        text("k3"),
        Emit("i0001", (MessageStart(), Delta("a"))),
        Cancel("i0004"),
        Finish("i0001"),
        Cancel("i0003"),
        text("k4"),
        fail_open,
        Archive(),
    ]
    starts: list[int] = []
    for item in script:
        clock.advance(10)
        if callable(item):
            now = await store.get_conversation(row.id, "u1")
            assert now is not None
            item = item(now.state)
        plan = await driver.do(row.id, item)
        if plan.append:
            starts.append(plan.append[0].seq)
        log = await records(store, row.id)
        stored = await store.get_conversation(row.id, "u1")
        assert stored is not None
        rebuilt = replay(log, created_at=START, append_starts=starts)
        run = stored.state.run
        assert rebuilt == replace(
            stored.state,
            run=None if run is None else replace(run, lease_expires_ms=0),
            queue=tuple(e for e in stored.state.queue if e.source != "server"),
        )
        for turn_id in (f"i{n:04}" for n in range(1, 13)):
            turn = await store.get_turn(row.id, turn_id)
            if turn is not None:
                assert turn.status == plan_status(log, turn_id)


def plan_status(log: list[EventRecord], turn_id: str) -> str:
    # The status the log gives a turn, read independently of the kernel.
    # RUN_ERROR names no run: it ends the one RUN_STARTED opened last.
    status, open_run = "queued", None
    for record in log:
        event = record.event
        if event.type == "RUN_STARTED":
            open_run = event.run_id
            if event.run_id == turn_id:
                status = "running"
        elif event.type == "RUN_FINISHED" and event.run_id == turn_id:
            status = "succeeded" if event.outcome.type == "success" else "cancelled"
        elif event.type == "RUN_ERROR" and open_run == turn_id:
            status = "failed"
        elif event.type == "CUSTOM" and event.name == "tack-kit.turn_dequeued":
            value = event.value
            if isinstance(value, dict) and value.get("turnId") == turn_id:
                status = "running" if value.get("reason") == "steered" else "cancelled"
    return status


# Reading ----------------------------------------------------------------------


async def test_a_page_reads_after_a_cursor_up_to_a_limit(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    await driver.do(row.id, text("k1"))

    first = await store.read_log(row.id, after=1, limit=2)
    rest = await store.read_log(row.id, after=3, limit=2)
    beyond = await store.read_log(row.id, after=9, limit=2)

    assert first is not None
    assert rest is not None
    assert beyond is not None
    assert ([r.seq for r in first.records], first.has_more, first.last_seq) == (
        [2, 3],
        True,
        4,
    )
    assert ([r.seq for r in rest.records], rest.has_more) == ([4], False)
    assert (beyond.records, beyond.has_more, beyond.last_seq, beyond.archived) == (
        (),
        False,
        4,
        False,
    )


async def test_a_page_says_archived_with_the_archive_records(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    row = await store.create_conversation("u1", "main", None)

    await Driver(store, clock).do(row.id, Archive())
    page = await store.read_log(row.id, after=0, limit=100)

    assert page is not None
    assert page.archived
    assert page.last_seq == len(page.records) == 3


async def test_due_runs_names_conversations_whose_lease_or_deadline_passed(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    leased = await store.create_conversation("u1", "main", None)
    renewed = await store.create_conversation("u1", "main", None)
    idle = await store.create_conversation("u1", "main", None)
    await driver.do(leased.id, text("k1"))  # lease to START + 30 000
    kept = turn_of(await driver.do(renewed.id, text("k2")))
    del idle

    clock.set(START + 29_999)
    await driver.do(renewed.id, Renew(kept))
    before = await store.due_runs(START + 29_999, limit=10)
    after = await store.due_runs(START + 30_000, limit=10)
    capped = await store.due_runs(START + 600_000, limit=1)

    assert list(before) == []
    assert list(after) == [leased.id]
    assert len(capped) == 1


async def test_a_run_is_due_once_its_deadline_passes_though_its_lease_holds(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    info = TextSource(client_turn_id="k1", max_seconds=40)
    running = turn_of(
        await driver.do(row.id, Accept("u1", info, meaning_hash="k1", text="hi"))
    )
    clock.set(START + 29_999)
    await driver.do(
        row.id, Renew(running)
    )  # lease to START + 59 999, deadline START + 40 000

    assert list(await store.due_runs(START + 40_000, limit=10)) == []
    assert list(await store.due_runs(START + 40_001, limit=10)) == [row.id]


async def test_purge_removes_everything_of_one_conversation(make: StoreFactory) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    gone = await store.create_conversation("u1", "main", None)
    kept = await store.create_conversation("u1", "main", None)
    await driver.do(gone.id, text("k1"))
    await driver.do(kept.id, text("k2"))

    await store.purge_conversation(gone.id)

    assert await store.read_log(gone.id, after=0, limit=10) is None
    assert await store.get_turn(gone.id, "i0001") is None
    assert len((await store.read_log(kept.id, after=0, limit=10)).records) == 4  # type: ignore[union-attr]
    assert list(await store.due_runs(START + 10**9, limit=10)) == [kept.id]


# Waking followers -------------------------------------------------------------


async def test_an_append_wakes_followers_and_an_empty_plan_does_not(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    store = make(clock, notifier)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    seen = notifier.generation(row.id)

    await driver.do(row.id, Renew("nope"))  # writes nothing
    assert notifier.generation(row.id) == seen

    await driver.do(row.id, text("k1"))
    assert notifier.generation(row.id) == seen + 1


async def test_a_purge_wakes_the_conversations_followers(make: StoreFactory) -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    store = make(clock, notifier)
    row = await store.create_conversation("u1", "main", None)
    follower = asyncio.create_task(
        notifier.wait(row.id, notifier.generation(row.id), START + 300_000)
    )
    for _ in range(5):
        await asyncio.sleep(0)

    await store.purge_conversation(row.id)

    await asyncio.wait_for(follower, 1)
    assert await store.read_log(row.id, after=0, limit=10) is None


async def test_a_negative_limit_is_refused_and_zero_reads_nothing(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    row = await store.create_conversation("u1", "main", None)
    page = await store.read_log(row.id, after=0, limit=0)
    listed = await store.list_conversations(
        "u1", scope=None, archived=False, after=None, limit=0
    )
    assert page is not None
    assert (page.records, listed) == ((), [])

    with pytest.raises(ValueError, match="limit"):
        await store.read_log(row.id, after=0, limit=-1)
    with pytest.raises(ValueError, match="limit"):
        await store.list_conversations(
            "u1", scope=None, archived=False, after=None, limit=-1
        )


# The view and active turns ---------------------------------------------------


async def test_the_view_holds_the_turns_steered_into_the_open_run(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    running = turn_of(await driver.do(row.id, text("k1")))
    steered = turn_of(await driver.do(row.id, text("k2")))
    await driver.do(row.id, Steer(running))
    seen: list[View] = []

    def look(view: View, now_ms: int) -> Plan:
        seen.append(view)
        return step(view, now_ms, Renew(running), lambda: "unused", SETTINGS)

    await store.transact(row.id, Need(), look)

    assert set(seen[0].turns) == {running, steered}


async def test_a_purged_conversation_stops_counting_toward_active_turns(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    gone = await store.create_conversation("u1", "main", None)
    kept = await store.create_conversation("u1", "main", None)
    await driver.do(gone.id, text("k1"))
    await store.purge_conversation(gone.id)
    seen: list[View] = []

    def look(view: View, now_ms: int) -> Plan:
        seen.append(view)
        return step(view, now_ms, Renew("nope"), lambda: "unused", SETTINGS)

    await store.transact(kept.id, Need(count_active_for="u1"), look)

    assert seen[0].active_turns == 0


async def test_a_card_answer_loads_its_card_and_counts_its_caller(
    make: StoreFactory,
) -> None:
    clock = ManualClock(START)
    store = make(clock, None)
    driver = Driver(store, clock)
    row = await store.create_conversation("u1", "main", None)
    running = turn_of(await driver.do(row.id, text("k1")))
    opened = (
        await driver.do(row.id, Emit(running, (CardOpen("confirm", ACTIONS, {}),)))
    ).result
    await driver.do(row.id, Finish(running))
    assert isinstance(opened, Emitted)
    info = CardSource(
        client_turn_id="k2", card_id=opened.ids[0], action="yes", max_seconds=600
    )

    plan = await driver.do(row.id, Accept("u1", info, meaning_hash="k2"))

    assert isinstance(plan.result, Accepted)
    assert plan.result.status == "running"
    card = await store.get_card(row.id, opened.ids[0])
    assert card is not None
    assert card.state == "answered"
