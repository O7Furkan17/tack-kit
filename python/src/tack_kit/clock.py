"""The server's one source of time (CONTRACT.md §2.4).

Times are in milliseconds since the Unix epoch, UTC.
"""

import asyncio
import bisect
import time
from operator import itemgetter
from typing import Protocol


class Clock(Protocol):
    """Reads the time and waits for it."""

    def now_ms(self) -> int:
        """The current time in milliseconds."""
        ...

    async def sleep_until(self, deadline_ms: int) -> None:
        """Return once `now_ms()` has reached the deadline."""
        ...


class SystemClock:
    """The host's wall clock."""

    def now_ms(self) -> int:
        """The wall-clock time in milliseconds."""
        return time.time_ns() // 1_000_000

    async def sleep_until(self, deadline_ms: int) -> None:
        """Return once the wall clock has reached the deadline.

        The clock is read again after each wait, in case it was set back.
        """
        while (remaining := deadline_ms - self.now_ms()) > 0:
            await asyncio.sleep(remaining / 1000)


class ManualClock:
    """A clock that moves only when a test moves it."""

    def __init__(self, start_ms: int) -> None:
        self._now = start_ms
        # Sorted by deadline, then by arrival.
        self._sleepers: list[tuple[int, asyncio.Future[None]]] = []

    @property
    def sleepers(self) -> int:
        """How many tasks wait on the clock, so a test can move it once they do."""
        return len(self._sleepers)

    def now_ms(self) -> int:
        """The clock's current time."""
        return self._now

    async def sleep_until(self, deadline_ms: int) -> None:
        """Return once the clock has been moved to the deadline or past it."""
        # The clock may be set back before the sleeper runs.
        while deadline_ms > self._now:
            entry = (deadline_ms, asyncio.get_running_loop().create_future())
            bisect.insort(self._sleepers, entry, key=itemgetter(0))
            try:
                await entry[1]
            except asyncio.CancelledError:
                if entry in self._sleepers:
                    self._sleepers.remove(entry)
                raise

    def advance(self, ms: int) -> None:
        """Move the clock forward by `ms` and wake the sleepers that are due.

        Raises:
            ValueError: If `ms` is negative; `set` moves the clock back.
        """
        if ms < 0:
            raise ValueError("advance moves the clock forward; use set to go back")
        self.set(self._now + ms)

    def set(self, ms: int) -> None:
        """Set the clock, forward or back, and wake the sleepers that are due."""
        self._now = ms
        while self._sleepers and self._sleepers[0][0] <= ms:
            _, future = self._sleepers.pop(0)
            if not future.done():
                future.set_result(None)
