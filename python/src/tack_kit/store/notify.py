"""Wakes the readers of a conversation when its log grows.

Take the generation before reading the store, so that a publish between the read
and the wait is not lost.
"""

import asyncio
from typing import Protocol

from tack_kit.clock import Clock


class Notifier(Protocol):
    """Tells the readers of a conversation that its log changed."""

    def publish(self, conversation_id: str) -> None:
        """Wake every reader of a conversation."""
        ...

    def generation(self, conversation_id: str) -> int:
        """The conversation's count of publishes."""
        ...

    async def wait(self, conversation_id: str, seen: int, deadline_ms: int) -> int:
        """Wait until the generation moves past `seen` or the deadline comes.

        Returns the generation at that time; `seen` means the wait timed out.
        """
        ...


class LocalNotifier:
    """Wakes the readers in this process."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._generations: dict[str, int] = {}
        self._waiters: dict[str, set[asyncio.Future[None]]] = {}

    @property
    def waiting(self) -> int:
        """How many waits are pending, across conversations."""
        return sum(len(waiters) for waiters in self._waiters.values())

    def publish(self, conversation_id: str) -> None:
        """Wake every reader of a conversation."""
        self._generations[conversation_id] = self.generation(conversation_id) + 1
        for waiter in self._waiters.pop(conversation_id, ()):
            if not waiter.done():
                waiter.set_result(None)

    def generation(self, conversation_id: str) -> int:
        """The conversation's count of publishes."""
        return self._generations.get(conversation_id, 0)

    async def wait(self, conversation_id: str, seen: int, deadline_ms: int) -> int:
        """Wait until the generation moves past `seen` or the deadline comes."""
        if self.generation(conversation_id) != seen:
            return self.generation(conversation_id)
        woken: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        waiters = self._waiters.setdefault(conversation_id, set())
        waiters.add(woken)
        timer = asyncio.ensure_future(self._clock.sleep_until(deadline_ms))
        try:
            await asyncio.wait((woken, timer), return_when=asyncio.FIRST_COMPLETED)
        finally:
            timer.cancel()
            woken.cancel()
            left = self._waiters.get(conversation_id)
            if left is not None:
                left.discard(woken)
                if not left:
                    del self._waiters[conversation_id]
            # The timer's cancellation must run so a manual clock drops it.
            await asyncio.gather(timer, return_exceptions=True)
        return self.generation(conversation_id)
