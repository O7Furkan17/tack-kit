"""Running handlers: output, merging, stopping, failure, recovery and history."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

import pytest

from tack_kit.clock import ManualClock
from tack_kit.contract import EventRecord
from tack_kit.log.kernel import MAX_RECORD_BYTES, Accepted, Plan, SendNow
from tack_kit.log.serialize import record_json
from tack_kit.settings import Settings
from tack_kit.store import LocalNotifier, MemoryStore, Need, Step
from tack_kit.turns import HistoryItem, RunEmitter, TurnError, TurnInput
from tack_kit.turns.service import TurnService

START = 1_764_000_000_000
Handler = Callable[[TurnInput, RunEmitter], Awaitable[None]]


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


class Chat:
    """One conversation served by a TurnService on a manual clock."""

    def __init__(self, handler: Handler, settings: Settings) -> None:
        self.clock = ManualClock(START)
        self.store = MemoryStore(clock=self.clock, notifier=LocalNotifier(self.clock))
        self.service = TurnService(
            self.store, handler, clock=self.clock, settings=settings
        )
        self.conversation_id = ""

    async def send(self, key: str, text: str = "hi") -> str:
        plan = await self.service.submit_text(
            self.conversation_id, "u1", client_turn_id=key, text=text
        )
        assert isinstance(plan.result, Accepted)
        return plan.result.turn_id

    async def events(self) -> list[EventRecord]:
        page = await self.store.read_log(self.conversation_id, after=0, limit=10_000)
        assert page is not None
        return [
            EventRecord.model_validate_json(record_json(r.seq, r.data))
            for r in page.records
        ]

    async def types(self) -> list[str]:
        return [r.event.type for r in await self.events()]

    async def deltas(self) -> list[str]:
        events = [r.event for r in await self.events()]
        answers = {
            e.message_id
            for e in events
            if e.type == "TEXT_MESSAGE_START" and e.role == "assistant"
        }
        return [
            e.delta
            for e in events
            if e.type == "TEXT_MESSAGE_CONTENT" and e.message_id in answers
        ]

    async def status(self, turn_id: str) -> str:
        row = await self.store.get_turn(self.conversation_id, turn_id)
        assert row is not None
        return row.status


@asynccontextmanager
async def chat(
    handler: Handler, settings: Settings | None = None
) -> AsyncGenerator[Chat]:
    c = Chat(handler, settings or Settings())
    row = await c.store.create_conversation("u1", "main", None)
    c.conversation_id = row.id
    async with asyncio.timeout(5), c.service.running():
        yield c


def gate() -> tuple[asyncio.Event, Callable[[], Awaitable[None]]]:
    event = asyncio.Event()

    async def wait() -> None:
        await asyncio.wait_for(event.wait(), 1)

    return event, wait


async def test_a_handler_answers_and_its_turn_succeeds() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write(f"you said {turn.text}")

    async with chat(handler) as c:
        turn = await c.send("k1", "hi")
        await settle()

        assert await c.deltas() == ["you said hi"]
        assert await c.status(turn) == "succeeded"
        assert (await c.types())[-4:] == [
            "TEXT_MESSAGE_START",
            "TEXT_MESSAGE_CONTENT",
            "TEXT_MESSAGE_END",
            "RUN_FINISHED",
        ]


async def test_the_first_write_lands_at_once_and_later_ones_merge_in_the_window() -> (
    None
):
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")
            await m.write("c")
            await wait()

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        assert await c.deltas() == ["a"]

        c.clock.advance(49)
        await settle()
        assert await c.deltas() == ["a"]
        c.clock.advance(1)
        await settle()
        assert await c.deltas() == ["a", "bc"]

        release.set()
        await settle()
        assert await c.deltas() == ["a", "bc"]


async def test_a_write_after_a_quiet_window_lands_at_once() -> None:
    step, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await wait()
            await m.write("b")
            await asyncio.wait_for(asyncio.Event().wait(), 1)

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        c.clock.advance(50)
        step.set()
        await settle()

        assert await c.deltas() == ["a", "b"]


async def test_the_end_of_a_message_carries_the_text_still_held() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")

    async with chat(handler) as c:
        await c.send("k1")
        await settle()

        assert await c.deltas() == ["a", "b"]


async def test_held_text_reaching_8_kib_is_written_without_waiting() -> None:
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("x" * 8_191)
            await m.write("y")
            await wait()

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        before = await c.deltas()

        assert before == ["a", "x" * 8_191 + "y"]
        release.set()


async def test_text_below_8_kib_waits_for_the_window() -> None:
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("x" * 8_191)
            await wait()

    async with chat(handler) as c:
        await c.send("k1")
        await settle()

        assert await c.deltas() == ["a"]
        release.set()


async def test_a_zero_window_writes_every_chunk_as_it_comes() -> None:
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            for part in "abc":
                await m.write(part)
            await wait()

    async with chat(handler, Settings(delta_merge_ms=0)) as c:
        await c.send("k1")
        await settle()

        assert await c.deltas() == ["a", "b", "c"]
        release.set()


def test_the_window_defaults_to_50_ms_and_history_to_200_messages() -> None:
    settings = Settings()

    assert (settings.delta_merge_ms, settings.history_max_messages) == (50, 200)


async def test_empty_writes_write_nothing_and_text_is_sanitized() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("")
            await m.write("a\x00b")

    async with chat(handler) as c:
        await c.send("k1")
        await settle()

        assert await c.deltas() == ["ab"]


async def test_a_tool_inside_a_message_is_written_after_the_text_before_it() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")
            async with out.tool("search"):
                pass
        async with out.tool(None):
            pass

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        events = await c.events()
        types = [e.event.type for e in events]
        start = next(e.event for e in events if e.event.type == "TOOL_CALL_START")

        assert types[-8:] == [
            "TEXT_MESSAGE_START",
            "TEXT_MESSAGE_CONTENT",
            "TEXT_MESSAGE_CONTENT",
            "TOOL_CALL_START",
            "TOOL_CALL_END",
            "TOOL_CALL_RESULT",
            "TEXT_MESSAGE_END",
            "RUN_FINISHED",
        ]
        assert types.count("TOOL_CALL_START") == 1
        assert start.tool_call_name == "search"
        assert start.parent_message_id is not None
        assert await c.deltas() == ["a", "b"]


async def test_a_second_open_message_fails_the_turn() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message(), out.message():
            pass

    async with chat(handler) as c:
        turn = await c.send("k1")
        await settle()

        assert await c.status(turn) == "failed"


async def test_text_too_long_for_one_record_is_split_into_records_that_fit() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write('"\\' * 40_000)

    async with chat(handler, Settings(delta_merge_ms=0)) as c:
        await c.send("k1")
        await settle()
        page = await c.store.read_log(c.conversation_id, after=0, limit=100)
        assert page is not None

        assert len(await c.deltas()) > 1
        assert "".join(await c.deltas()) == '"\\' * 40_000
        assert all(
            len(record_json(r.seq, r.data)) <= MAX_RECORD_BYTES for r in page.records
        )


async def test_a_crash_fails_the_turn_with_turn_failed_and_logs_the_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        raise KeyError("secret")

    async with chat(handler) as c:
        turn = await c.send("k1")
        await settle()
        last = (await c.events())[-1].event

        assert await c.status(turn) == "failed"
        assert last.type == "RUN_ERROR"
        assert last.code == "turn_failed"
        assert any(
            r.name == "tack_kit.turns" and r.exc_info is not None
            for r in caplog.records
        )


async def test_a_crash_closes_the_message_with_the_text_still_held() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")
            raise RuntimeError

    async with chat(handler) as c:
        await c.send("k1")
        await settle()

        assert await c.deltas() == ["a", "b"]
        assert (await c.types())[-1] == "RUN_ERROR"


async def test_a_turn_error_ends_the_turn_with_the_apps_code() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        raise TurnError("quota_exceeded", "You used up today's quota.", retryable=False)

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        last = (await c.events())[-1].event

        assert last.type == "RUN_ERROR"
        assert (last.code, last.message) == (
            "quota_exceeded",
            "You used up today's quota.",
        )


async def test_a_turn_error_raised_from_another_error_logs_that_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        try:
            raise ValueError("provider said no")
        except ValueError as error:
            raise TurnError("model_refused", "The model refused.") from error

    async def plain(turn: TurnInput, out: RunEmitter) -> None:
        try:
            raise ValueError("only context")
        except ValueError:
            raise TurnError("quota_exceeded", "You used up today's quota.")  # noqa: B904

    async with chat(plain) as c:
        await c.send("k1")
        await settle()
    assert not [r for r in caplog.records if r.name == "tack_kit.turns"]
    async with chat(handler) as c:
        await c.send("k1")
        await settle()
    logged = [r for r in caplog.records if r.name == "tack_kit.turns"]
    assert len(logged) == 1
    assert logged[0].levelname == "WARNING"
    assert logged[0].exc_info is not None
    assert "provider said no" in caplog.text
    assert "model_refused" in logged[0].getMessage()


async def test_a_stop_cancels_the_handler_and_drops_the_held_text() -> None:
    cancelled = asyncio.Event()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        try:
            async with out.message() as m:
                await m.write("a")
                await m.write("b")
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async with chat(handler) as c:
        turn = await c.send("k1")
        await settle()

        await c.service.cancel(c.conversation_id, "u1", turn)
        await settle()
        c.clock.advance(1_000)
        await settle()

        assert cancelled.is_set()
        assert await c.deltas() == ["a"]
        assert await c.status(turn) == "cancelled"


async def test_queued_turns_run_one_at_a_time_in_order() -> None:
    seen: list[str] = []
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        seen.append(f"start {turn.text}")
        if turn.text == "one":
            await wait()
        seen.append(f"end {turn.text}")

    async with chat(handler) as c:
        await c.send("k1", "one")
        await c.send("k2", "two")
        await settle()
        assert seen == ["start one"]

        release.set()
        await settle()

        assert seen == ["start one", "end one", "start two", "end two"]


async def test_the_next_turn_waits_until_a_stopped_handler_has_finished() -> None:
    seen: list[str] = []
    unwound, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        seen.append(f"start {turn.text}")
        if turn.text != "one":
            return
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.shield(wait())
            seen.append("one unwound")

    async with chat(handler) as c:
        first = await c.send("k1", "one")
        await c.send("k2", "two")
        await settle()

        await c.service.cancel(c.conversation_id, "u1", first)
        await settle()
        # The cancel paused the queue; the next turn sent starts it (§5.1 rule 6).
        await c.send("k3", "three")
        await settle()
        assert seen == ["start one"]

        unwound.set()
        await settle()
        assert seen == ["start one", "one unwound", "start two", "start three"]


async def test_sent_now_turns_start_together_with_the_joined_texts() -> None:
    inputs: list[TurnInput] = []

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        inputs.append(turn)
        if turn.text == "one":
            await asyncio.Event().wait()

    async with chat(handler) as c:
        first = await c.send("k1", "one")
        await c.send("k2", "two")
        third = await c.send("k3", "three")
        await settle()

        await c.service.command(c.conversation_id, SendNow(third))
        await settle()

        assert await c.status(first) == "cancelled"
        assert [t.text for t in inputs] == ["one", "two"]
        assert [j.text for j in inputs[-1].joined] == ["three"]
        assert [h.text for h in inputs[-1].history][-2:] == ["two", "three"]


async def test_heartbeats_keep_a_quiet_handler_alive_until_its_deadline() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        await asyncio.Event().wait()

    async with chat(handler, Settings(turn_default_seconds=60)) as c:
        turn = await c.send("k1")
        await settle()
        for _ in range(6):
            c.clock.advance(10_000)
            await settle()
        assert await c.status(turn) == "running"

        c.clock.advance(1)
        await c.service.sweep_once()
        await settle()

        last = (await c.events())[-1].event
        assert last.type == "RUN_ERROR"
        assert last.code == "turn_timeout"
        assert c.service.handlers_running == 0


async def test_a_sweep_ends_a_run_whose_worker_stopped_and_starts_the_next() -> None:
    clock = ManualClock(START)
    store = MemoryStore(clock=clock, notifier=LocalNotifier(clock))
    seen: list[str] = []

    async def hang(turn: TurnInput, out: RunEmitter) -> None:
        await asyncio.Event().wait()

    async def note(turn: TurnInput, out: RunEmitter) -> None:
        seen.append(turn.text or "")

    gone = TurnService(store, hang, clock=clock, settings=Settings())
    live = TurnService(store, note, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with asyncio.timeout(5), gone.running():
        first = await gone.submit_text(row.id, "u1", client_turn_id="k1", text="one")
        await gone.submit_text(row.id, "u1", client_turn_id="k2", text="two")
        await settle()
    async with asyncio.timeout(5), live.running():
        clock.advance(29_999)
        assert await live.sweep_once() == 0
        clock.advance(1)
        assert await live.sweep_once() == 1
        await settle()

    assert isinstance(first.result, Accepted)
    turn = await store.get_turn(row.id, first.result.turn_id)
    assert turn is not None
    assert turn.status == "failed"
    assert seen == ["two"]


async def test_the_handler_gets_the_history_with_interrupted_answers_marked() -> None:
    histories: list[tuple[HistoryItem, ...]] = []

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        histories.append(turn.history)
        async with out.message() as m:
            await m.write(f"re {turn.text}")
            if turn.text == "two":
                await asyncio.Event().wait()

    async with chat(handler) as c:
        await c.send("k1", "one")
        await settle()
        second = await c.send("k2", "two")
        await settle()
        await c.service.cancel(c.conversation_id, "u1", second)
        await settle()
        await c.send("k3", "three")
        await settle()

    assert [(h.role, h.text, h.interrupted) for h in histories[-1]] == [
        ("user", "one", False),
        ("assistant", "re one", False),
        ("user", "two", False),
        ("assistant", "re two", True),
        ("user", "three", False),
    ]


async def test_the_history_holds_the_last_messages_up_to_the_limit() -> None:
    histories: list[tuple[HistoryItem, ...]] = []

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        histories.append(turn.history)
        async with out.message() as m:
            await m.write(f"re {turn.text}")

    async with chat(handler, Settings(history_max_messages=3)) as c:
        for n in range(3):
            await c.send(f"k{n}", str(n))
            await settle()

    assert [h.text for h in histories[-1]] == ["1", "re 1", "2"]


async def test_a_failed_background_write_fails_the_turn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, wait = gate()

    class Flaky(MemoryStore):
        armed = False

        async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
            if self.armed:
                self.armed = False
                raise RuntimeError("the store went away")
            return await super().transact(conversation_id, need, step)

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")
            await wait()

    clock = ManualClock(START)
    store = Flaky(clock=clock, notifier=LocalNotifier(clock))
    service = TurnService(store, handler, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with asyncio.timeout(5), service.running():
        plan = await service.submit_text(row.id, "u1", client_turn_id="k1", text="hi")
        await settle()
        store.armed = True
        clock.advance(50)
        await settle()
        assert isinstance(plan.result, Accepted)
        turn = await store.get_turn(row.id, plan.result.turn_id)

    assert turn is not None
    assert turn.status == "failed"
    assert any(r.exc_info is not None for r in caplog.records)


async def test_a_failed_answer_is_marked_interrupted_in_the_history() -> None:
    histories: list[tuple[HistoryItem, ...]] = []

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        histories.append(turn.history)
        async with out.message() as m:
            await m.write(f"re {turn.text}")
        if turn.text == "one":
            raise RuntimeError

    async with chat(handler) as c:
        await c.send("k1", "one")
        await settle()
        await c.send("k2", "two")
        await settle()

    assert [(h.text, h.interrupted) for h in histories[-1]] == [
        ("one", False),
        ("re one", True),
        ("two", False),
    ]


async def test_a_handler_whose_run_another_worker_ended_stops_at_its_heartbeat() -> (
    None
):
    clock = ManualClock(START)
    store = MemoryStore(clock=clock, notifier=LocalNotifier(clock))

    async def hang(turn: TurnInput, out: RunEmitter) -> None:
        await asyncio.Event().wait()

    here = TurnService(store, hang, clock=clock, settings=Settings())
    there = TurnService(store, hang, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with asyncio.timeout(5), here.running(), there.running():
        plan = await here.submit_text(row.id, "u1", client_turn_id="k1", text="one")
        await settle()
        assert isinstance(plan.result, Accepted)
        await there.cancel(row.id, "u1", plan.result.turn_id)
        await settle()
        assert here.handlers_running == 1

        clock.advance(10_000)
        await settle()

        assert here.handlers_running == 0


class Flaky(MemoryStore):
    """A store whose next transactions fail on demand."""

    fail_next = 0
    fail_for: str | None = None

    async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
        if self.fail_next > 0 or conversation_id == self.fail_for:
            self.fail_next = max(0, self.fail_next - 1)
            raise RuntimeError("the store went away")
        return await super().transact(conversation_id, need, step)


async def test_a_cancelled_request_still_starts_the_handler_it_committed() -> None:
    started = asyncio.Event()

    committed = asyncio.Event()

    class Slow(MemoryStore):
        # Commits, then yields, so the caller can be cancelled after the commit.
        async def transact(self, conversation_id: str, need: Need, step: Step) -> Plan:
            plan = await super().transact(conversation_id, need, step)
            committed.set()
            await asyncio.sleep(0)
            return plan

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        started.set()

    clock = ManualClock(START)
    store = Slow(clock=clock)
    service = TurnService(store, handler, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with asyncio.timeout(5), service.running():
        request = asyncio.create_task(
            service.submit_text(row.id, "u1", client_turn_id="k1", text="hi")
        )
        await committed.wait()
        request.cancel()
        await settle()

        assert started.is_set()


async def test_a_shutdown_drops_the_text_still_held() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")
            await asyncio.Event().wait()

    c = Chat(handler, Settings())
    row = await c.store.create_conversation("u1", "main", None)
    c.conversation_id = row.id
    async with asyncio.timeout(5), c.service.running():
        await c.send("k1")
        await settle()

    assert await c.deltas() == ["a"]


async def test_a_run_stopped_while_it_waits_keeps_the_next_one_waiting_too() -> None:
    seen: list[str] = []
    unwound, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        seen.append(f"start {turn.text}")
        if turn.text != "one":
            return
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.shield(wait())
            seen.append("one unwound")

    async with chat(handler) as c:
        first = await c.send("k1", "one")
        second = await c.send("k2", "two")
        await c.send("k3", "three")
        await settle()
        await c.service.cancel(c.conversation_id, "u1", first)
        await settle()
        await c.service.cancel(c.conversation_id, "u1", second)
        await settle()
        await c.send("k4", "four")
        await settle()
        assert seen == ["start one"]

        unwound.set()
        await settle()
        assert seen == ["start one", "one unwound", "start three", "start four"]


async def test_a_failed_heartbeat_neither_stops_renewal_nor_loses_the_finish() -> None:
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        await wait()

    clock = ManualClock(START)
    store = Flaky(clock=clock, notifier=LocalNotifier(clock))
    service = TurnService(store, handler, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with asyncio.timeout(5), service.running():
        plan = await service.submit_text(row.id, "u1", client_turn_id="k1", text="hi")
        await settle()
        store.fail_next = 1
        clock.advance(10_000)
        await settle()
        clock.advance(10_000)
        await settle()
        clock.advance(15_000)
        await settle()
        release.set()
        await settle()
        assert isinstance(plan.result, Accepted)
        turn = await store.get_turn(row.id, plan.result.turn_id)

    assert turn is not None
    assert turn.status == "succeeded"


async def test_a_purged_conversation_stops_its_handler() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        await asyncio.Event().wait()

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        await c.store.purge_conversation(c.conversation_id)
        c.clock.advance(10_000)
        await settle()

        assert c.service.handlers_running == 0


async def test_turns_sent_now_reach_the_handler_with_their_page_context() -> None:
    inputs: list[TurnInput] = []

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        inputs.append(turn)
        if turn.text == "one":
            await asyncio.Event().wait()

    async with chat(handler) as c:
        await c.send("k1", "one")
        for key, text, url in (("k2", "two", "a"), ("k3", "three", "b")):
            plan = await c.service.submit_text(
                c.conversation_id,
                "u1",
                client_turn_id=key,
                text=text,
                page_context={"url": url},
            )
            assert isinstance(plan.result, Accepted)
            third = plan.result.turn_id
        await settle()
        await c.service.command(c.conversation_id, SendNow(third))
        await settle()

        assert inputs[-1].page_context == {"url": "a"}
        assert [(j.text, j.page_context) for j in inputs[-1].joined] == [
            ("three", {"url": "b"})
        ]


async def test_a_tool_whose_step_raised_is_closed_when_the_handler_goes_on() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        try:
            async with out.tool("Searching"):
                raise ValueError
        except ValueError:
            pass
        async with out.message() as m:
            await m.write("no results")

    async with chat(handler) as c:
        turn = await c.send("k1")
        await settle()
        types = await c.types()

        assert types.count("TOOL_CALL_END") == 1
        assert types.index("TOOL_CALL_END") < types.index("TEXT_MESSAGE_START", 3)
        assert await c.status(turn) == "succeeded"


async def test_a_message_whose_writer_raised_is_closed_with_its_text() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        try:
            async with out.message() as m:
                await m.write("a")
                await m.write("b")
                raise ValueError
        except ValueError:
            pass
        async with out.message() as m:
            await m.write("retry")

    async with chat(handler) as c:
        turn = await c.send("k1")
        await settle()

        assert await c.deltas() == ["a", "b", "retry"]
        assert await c.status(turn) == "succeeded"


async def test_a_failing_conversation_does_not_stop_the_sweep_of_the_others() -> None:
    clock = ManualClock(START)
    store = Flaky(clock=clock, notifier=LocalNotifier(clock))

    async def hang(turn: TurnInput, out: RunEmitter) -> None:
        await asyncio.Event().wait()

    gone = TurnService(store, hang, clock=clock, settings=Settings())
    live = TurnService(store, hang, clock=clock, settings=Settings())
    rows = [await store.create_conversation("u1", "main", None) for _ in range(2)]
    async with asyncio.timeout(5), gone.running():
        for row in rows:
            await gone.submit_text(row.id, "u1", client_turn_id="k", text="hi")
        await settle()
    store.fail_for = rows[0].id
    async with asyncio.timeout(5), live.running():
        clock.advance(30_000)
        await live.sweep_once()

        assert list(await store.due_runs(clock.now_ms(), limit=10)) == [rows[0].id]


async def test_a_stopped_service_refuses_commands() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        return

    clock = ManualClock(START)
    store = MemoryStore(clock=clock)
    service = TurnService(store, handler, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with service.running():
        pass

    with pytest.raises(RuntimeError, match="not running"):
        await service.submit_text(row.id, "u1", client_turn_id="k1", text="hi")
    page = await store.read_log(row.id, after=0, limit=10)
    assert page is not None
    assert page.records == ()


async def test_a_handler_that_swallows_a_failed_write_still_fails() -> None:
    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("b")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return

    clock = ManualClock(START)
    store = Flaky(clock=clock, notifier=LocalNotifier(clock))
    service = TurnService(store, handler, clock=clock, settings=Settings())
    row = await store.create_conversation("u1", "main", None)
    async with asyncio.timeout(5), service.running():
        plan = await service.submit_text(row.id, "u1", client_turn_id="k1", text="hi")
        await settle()
        store.fail_next = 1
        clock.advance(50)
        await settle()
        assert isinstance(plan.result, Accepted)
        turn = await store.get_turn(row.id, plan.result.turn_id)

    assert turn is not None
    assert turn.status == "failed"


async def test_held_text_is_measured_in_utf8_bytes() -> None:
    release, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await m.write("\u00e9" * 4_096)  # 8 192 bytes, 4 096 characters
            await wait()

    async with chat(handler) as c:
        await c.send("k1")
        await settle()

        assert await c.deltas() == ["a", "\u00e9" * 4_096]
        release.set()


async def test_the_window_runs_from_the_last_write_that_landed() -> None:
    step, wait = gate()

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        async with out.message() as m:
            await m.write("a")
            await wait()
            await m.write("b")
            await asyncio.Event().wait()

    async with chat(handler) as c:
        await c.send("k1")
        await settle()
        c.clock.advance(30)
        step.set()
        await settle()
        c.clock.advance(19)
        await settle()
        assert await c.deltas() == ["a"]

        c.clock.advance(1)  # 50 ms after "a" landed, not after "b"
        await settle()
        assert await c.deltas() == ["a", "b"]


async def test_a_timed_out_answer_is_interrupted_and_a_long_log_is_read_whole() -> None:
    histories: list[tuple[HistoryItem, ...]] = []

    async def handler(turn: TurnInput, out: RunEmitter) -> None:
        histories.append(turn.history)
        async with out.message() as m:
            if turn.text == "long":
                for _ in range(1_200):
                    await m.write("x")
            else:
                await m.write("start")
                await asyncio.Event().wait()

    settings = Settings(delta_merge_ms=0, turn_default_seconds=60)
    async with chat(handler, settings) as c:
        await c.send("k1", "slow")
        await settle()
        c.clock.advance(60_001)
        await c.service.sweep_once()
        await settle()
        await c.send("k2", "long")
        while c.service.handlers_running:
            await asyncio.sleep(0)
        await c.send("k3", "last")
        await settle()

    assert [(h.text, h.interrupted) for h in histories[-1]] == [
        ("slow", False),
        ("start", True),
        ("long", False),
        ("x" * 1_200, False),
        ("last", False),
    ]
