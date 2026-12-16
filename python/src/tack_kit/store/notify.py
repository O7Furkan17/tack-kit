"""Wakes the readers of a conversation when its log grows.

A wake carries no data: a woken reader reads the store again. A reader takes
the generation before it reads, so a publish that lands between its read and
its wait is never lost.
"""

import asyncio
from typing import Protocol

from tack_kit.clock import Clock


class Notifier(Protocol):
    """Tells the readers of a conversation that its log changed."""

    def publish(self, conversation_id: str) -> None:
        """Wake every reader of a conversation.

        Args:
            conversation_id: The conversation whose log changed.
        """
        ...

    def generation(self, conversation_id: str) -> int:
        """The conversation's count of publishes.

        Args:
            conversation_id: The conversation.

        Returns:
            A number that grows with each publish.
        """
        ...

    async def wait(self, conversation_id: str, seen: int, deadline_ms: int) -> int:
        """Wait until the generation moves past `seen` or the deadline comes.

        Args:
            conversation_id: The conversation.
            seen: The generation the reader took before its last read.
            deadline_ms: When to stop waiting, on the server's clock.

        Returns:
            The generation when the wait ends; `seen` when it timed out.
            Returns at once when the generation already differs from `seen`.
        """
        ...


class LocalNotifier:
    """Wakes the readers in this process.

    Args:
        clock: The clock deadlines are measured on.
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._generations: dict[str, int] = {}
        self._waiters: dict[str, set[asyncio.Future[None]]] = {}

    @property
    def waiting(self) -> int:
        """How many waits are pending, across conversations."""
        return sum(len(waiters) for waiters in self._waiters.values())

    def publish(self, conversation_id: str) -> None:
        """Wake every reader of a conversation.

        Args:
            conversation_id: The conversation whose log changed.
        """
        self._generations[conversation_id] = self.generation(conversation_id) + 1
        for waiter in self._waiters.pop(conversation_id, ()):
            if not waiter.done():
                waiter.set_result(None)

    def generation(self, conversation_id: str) -> int:
        """The conversation's count of publishes.

        Args:
            conversation_id: The conversation.

        Returns:
            The number of publishes so far.
        """
        return self._generations.get(conversation_id, 0)

    async def wait(self, conversation_id: str, seen: int, deadline_ms: int) -> int:
        """Wait until the generation moves past `seen` or the deadline comes.

        Args:
            conversation_id: The conversation.
            seen: The generation the reader took before its last read.
            deadline_ms: When to stop waiting, on the server's clock.

        Returns:
            The generation when the wait ends; `seen` when it timed out.
            Returns at once when the generation already differs from `seen`.
        """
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
