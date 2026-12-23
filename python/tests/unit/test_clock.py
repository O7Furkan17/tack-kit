import asyncio
import time
from collections.abc import Awaitable

import pytest

from tack_kit.clock import ManualClock, SystemClock


async def _woken(task: Awaitable[object]) -> None:
    # Fail instead of hanging.
    await asyncio.wait_for(task, 1)


async def _sleeper(clock: ManualClock, deadline: int, woke: list[int]) -> None:
    await clock.sleep_until(deadline)
    woke.append(deadline)


async def test_advancing_wakes_due_sleepers_in_deadline_order() -> None:
    clock = ManualClock(1_000)
    woke: list[int] = []
    tasks = [
        asyncio.create_task(_sleeper(clock, deadline, woke))
        for deadline in (1_030, 1_010, 1_020)
    ]
    await asyncio.sleep(0)

    clock.advance(30)
    await _woken(asyncio.gather(*tasks))

    assert woke == [1_010, 1_020, 1_030]
    assert clock.now_ms() == 1_030


async def test_sleepers_with_one_deadline_wake_in_the_order_they_arrived() -> None:
    clock = ManualClock(1_000)
    woke: list[str] = []

    async def sleeper(name: str) -> None:
        await clock.sleep_until(1_010)
        woke.append(name)

    tasks = [asyncio.create_task(sleeper(name)) for name in "abc"]
    await asyncio.sleep(0)

    clock.advance(10)
    await _woken(asyncio.gather(*tasks))

    assert woke == ["a", "b", "c"]


async def test_a_sleeper_wakes_at_its_deadline_and_not_before() -> None:
    clock = ManualClock(1_000)
    woke: list[int] = []
    early = asyncio.create_task(_sleeper(clock, 1_010, woke))
    late = asyncio.create_task(_sleeper(clock, 1_020, woke))
    await asyncio.sleep(0)

    clock.advance(15)
    await _woken(early)
    await asyncio.sleep(0)
    assert woke == [1_010]
    assert not late.done()

    clock.set(1_020)
    await _woken(late)
    assert woke == [1_010, 1_020]


async def test_a_deadline_already_reached_returns_at_once() -> None:
    clock = ManualClock(1_000)

    async with asyncio.timeout(1):
        await clock.sleep_until(1_000)
        await clock.sleep_until(999)


async def test_setting_the_clock_back_wakes_no_one() -> None:
    clock = ManualClock(1_000)
    woke: list[int] = []
    task = asyncio.create_task(_sleeper(clock, 1_010, woke))
    await asyncio.sleep(0)

    clock.set(900)
    await asyncio.sleep(0)
    assert clock.now_ms() == 900
    assert not task.done()

    clock.set(1_010)
    await _woken(task)
    assert woke == [1_010]


async def test_a_cancelled_sleeper_does_not_break_the_others() -> None:
    clock = ManualClock(1_000)
    woke: list[int] = []
    cancelled = asyncio.create_task(_sleeper(clock, 1_010, woke))
    other = asyncio.create_task(_sleeper(clock, 1_020, woke))
    await asyncio.sleep(0)

    # The clock moves before the cancelled task runs again.
    cancelled.cancel()
    clock.advance(20)
    await _woken(other)

    assert cancelled.cancelled()
    assert woke == [1_020]


async def test_a_cancelled_sleeper_is_forgotten_at_once() -> None:
    clock = ManualClock(1_000)
    tasks = [asyncio.create_task(clock.sleep_until(9_000)) for _ in range(3)]
    await asyncio.sleep(0)
    assert clock.sleepers == 3

    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)

    assert clock.sleepers == 0


async def test_a_sleeper_woken_then_set_back_sleeps_on() -> None:
    # Set past the deadline and back before the sleeper runs.
    clock = ManualClock(1_000)
    woke: list[int] = []
    task = asyncio.create_task(_sleeper(clock, 1_010, woke))
    await asyncio.sleep(0)

    clock.set(1_010)
    clock.set(900)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert woke == []
    assert clock.sleepers == 1

    clock.set(1_010)
    await _woken(task)
    assert woke == [1_010]


def test_the_manual_clock_only_moves_forward_with_advance() -> None:
    with pytest.raises(ValueError, match="advance"):
        ManualClock(1_000).advance(-1)


def test_the_system_clock_reads_unix_milliseconds() -> None:
    before = time.time_ns() // 1_000_000
    now = SystemClock().now_ms()
    after = time.time_ns() // 1_000_000

    assert before <= now <= after


async def test_the_system_clock_sleeps_again_while_the_wall_clock_is_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As if the wall clock had been set back during the first wait.
    readings = iter([1_000, 1_010, 1_020])
    monkeypatch.setattr(time, "time_ns", lambda: next(readings) * 1_000_000)

    async with asyncio.timeout(1):
        await SystemClock().sleep_until(1_020)

    assert next(readings, None) is None
