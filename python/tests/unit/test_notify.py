import asyncio
from collections.abc import Awaitable
from typing import TypeVar

from tack_kit.clock import ManualClock
from tack_kit.store import LocalNotifier

START = 1_764_000_000_000
T = TypeVar("T")


async def _bounded(waiting: Awaitable[T]) -> T:
    # A lost wake would otherwise hang the suite instead of failing it.
    return await asyncio.wait_for(waiting, 1)


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_a_publish_wakes_a_waiter_with_the_new_generation() -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    seen = notifier.generation("c1")
    waiter = asyncio.create_task(notifier.wait("c1", seen, START + 1000))
    await _settle()

    notifier.publish("c1")

    assert await _bounded(waiter) == seen + 1


async def test_a_publish_between_reading_and_waiting_is_not_lost() -> None:
    notifier = LocalNotifier(ManualClock(START))
    seen = notifier.generation("c1")

    notifier.publish("c1")  # lands after the follower read, before it waits

    assert await _bounded(notifier.wait("c1", seen, START + 1000)) == seen + 1


async def test_a_wait_ends_at_its_deadline_with_the_same_generation() -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    waiter = asyncio.create_task(notifier.wait("c1", 0, START + 1000))
    await _settle()

    clock.set(START + 999)
    await _settle()
    assert not waiter.done()
    clock.set(START + 1000)

    assert await _bounded(waiter) == 0


async def test_a_publish_wakes_only_its_own_conversation() -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    other = asyncio.create_task(notifier.wait("c2", 0, START + 1000))
    mine = asyncio.create_task(notifier.wait("c1", 0, START + 1000))
    await _settle()

    notifier.publish("c1")
    await _settle()

    assert mine.done()
    assert not other.done()
    clock.set(START + 1000)
    assert await _bounded(other) == 0


async def test_every_waiter_of_a_conversation_wakes() -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    waiters = [
        asyncio.create_task(notifier.wait("c1", 0, START + 1000)) for _ in range(3)
    ]
    await _settle()

    notifier.publish("c1")

    assert await _bounded(asyncio.gather(*waiters)) == [1, 1, 1]


async def test_waiting_leaves_nothing_behind() -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    waiter = asyncio.create_task(notifier.wait("c1", 0, START + 1000))
    await _settle()
    notifier.publish("c1")
    await _bounded(waiter)
    timed = asyncio.create_task(notifier.wait("c2", 0, START + 10))
    await _settle()
    clock.set(START + 10)
    await _bounded(timed)

    assert notifier.waiting == 0
    assert notifier._waiters == {}  # pyright: ignore[reportPrivateUsage]
    assert clock.sleepers == 0


async def test_a_woken_wait_drops_its_timer_and_its_entry_before_it_returns() -> None:
    clock = ManualClock(START)
    notifier = LocalNotifier(clock)
    seen = notifier.generation("c1")

    async def wait_then_look() -> tuple[int, int, int]:
        result = await notifier.wait("c1", seen, START + 1000)
        # Read before yielding to the loop: nothing may be left for later.
        return result, clock.sleepers, len(notifier._waiters)  # pyright: ignore[reportPrivateUsage]

    looking = asyncio.create_task(wait_then_look())
    await _settle()
    notifier.publish("c1")

    assert await _bounded(looking) == (seen + 1, 0, 0)
