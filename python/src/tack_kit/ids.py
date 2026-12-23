"""Mints every wire id the server writes (CONTRACT.md §2.3, §2.9)."""

import secrets
import uuid
from typing import Final

from tack_kit.clock import Clock

_COUNTER_MAX: Final = 0xFFF


class Uuid7Ids:
    """Mints UUIDv7 ids, each greater than the one this instance minted before.

    A counter follows the timestamp (RFC 9562 §6.2, method 1); when it is full,
    the id borrows the next millisecond. Use one instance per process, on one
    event loop, so that ids break ties between conversations (§7.2).
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._last_ms = -1
        self._counter = 0

    def __call__(self) -> str:
        """Mint an id."""
        now = self._clock.now_ms()
        if now > self._last_ms:
            self._last_ms, self._counter = now, secrets.randbits(11)
        elif self._counter < _COUNTER_MAX:
            self._counter += 1
        else:
            self._last_ms, self._counter = self._last_ms + 1, secrets.randbits(11)
        value = (
            self._last_ms << 80
            | 0x7 << 76
            | self._counter << 64
            | 0b10 << 62
            | secrets.randbits(62)
        )
        return str(uuid.UUID(int=value))
