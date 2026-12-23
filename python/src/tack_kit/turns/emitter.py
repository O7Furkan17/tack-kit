"""The emitter a handler writes through, with text merging (internal)."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Final

from tack_kit.clock import Clock
from tack_kit.contract import TextMessageContent
from tack_kit.contract.wire import MAX_SAFE_INTEGER
from tack_kit.log.kernel import (
    MAX_RECORD_BYTES,
    Delta,
    Emit,
    EmitOp,
    Emitted,
    MessageEnd,
    MessageStart,
    ToolEnd,
    ToolStart,
)
from tack_kit.log.sanitize import sanitize, split_text
from tack_kit.log.serialize import event_json, record_json
from tack_kit.turns.handler import JoinedTurn, MessageWriter

MERGE_FLUSH_BYTES: Final = 8_192


def _delta_budget() -> int:
    # Worst-case envelope: longest id, seq and timestamp.
    event = TextMessageContent(
        timestamp=MAX_SAFE_INTEGER, message_id="m" * 128, delta="a"
    )
    return MAX_RECORD_BYTES - (
        len(record_json(MAX_SAFE_INTEGER, event_json(event))) - 1
    )


_DELTA_BUDGET: Final = _delta_budget()

Send = Callable[[Emit], Awaitable[Emitted]]
"""Commits an Emit; raises CancelledError when the run is fenced."""


class _Writer:
    def __init__(self, emitter: "RunEmitterImpl", message_id: str) -> None:
        self._emitter = emitter
        self._message_id = message_id
        self._held: list[str] = []
        self._held_bytes = 0
        self._last_write_ms: int | None = None
        self._timer: asyncio.Task[None] | None = None

    @property
    def message_id(self) -> str:
        return self._message_id

    async def write(self, text: str) -> None:
        text = sanitize(text)
        self._held.append(text)
        self._held_bytes += len(text.encode())
        window = self._emitter.window_ms
        now = self._emitter.clock.now_ms()
        quiet = self._last_write_ms is None or now >= self._last_write_ms + window
        if self._held_bytes >= MERGE_FLUSH_BYTES or (quiet and self._timer is None):
            await self.flush()
        elif self._timer is None:
            assert self._last_write_ms is not None
            due = self._last_write_ms + window
            self._timer = asyncio.create_task(self._flush_at(due))

    async def _flush_at(self, due_ms: int) -> None:
        await self._emitter.clock.sleep_until(due_ms)
        self._timer = None
        try:
            await self.flush()
        except asyncio.CancelledError:
            raise
        except BaseException as error:
            self._emitter.fail(error)

    def take(self) -> tuple[EmitOp, ...]:
        """Remove the held text, as the Delta operations that write it."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        text = "".join(self._held)
        self._held.clear()
        self._held_bytes = 0
        if text:
            self._last_write_ms = self._emitter.clock.now_ms()
        return tuple(
            Delta(part) for part in split_text(text, budget_bytes=_DELTA_BUDGET)
        )

    async def flush(self) -> None:
        ops = self.take()
        if ops:
            await self._emitter.send(ops)

    def drop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._held.clear()


class RunEmitterImpl:
    """The fenced emitter of one run.

    Every write is one append. Once the run is no longer open, a write raises
    CancelledError.

    Args:
        window_ms: The text merging window; 0 writes every chunk at once.
        fail: Called when a background write fails, to end the turn.
    """

    def __init__(
        self,
        send: Callable[[tuple[EmitOp, ...]], Awaitable[tuple[str, ...]]],
        clock: Clock,
        window_ms: int,
        fail: Callable[[BaseException], None],
        steer: Callable[[], Awaitable[tuple[JoinedTurn, ...]]],
        sent_now: "SendNowSignal",
    ) -> None:
        self._send = send
        self._steer = steer
        self._sent_now = sent_now
        self.clock = clock
        self.window_ms = window_ms
        self.fail = fail
        self._writer: _Writer | None = None
        self._lock = asyncio.Lock()

    async def send(self, ops: tuple[EmitOp, ...]) -> tuple[str, ...]:
        """Commit operations for this run and return the ids they minted."""
        # A timer write and a handler write must not interleave.
        async with self._lock:
            return await self._send(ops)

    async def wait_send_now(self) -> None:
        """Wait for a send now; see `RunEmitter.wait_send_now`."""
        await self._sent_now.wait()

    async def steer(self) -> tuple[JoinedTurn, ...]:
        """Take queued text turns; see `RunEmitter.steer`."""
        if self._writer is not None:
            raise RuntimeError("close the message before taking queued turns")
        async with self._lock:
            return await self._steer()

    @asynccontextmanager
    async def message(self) -> AsyncGenerator[MessageWriter]:
        """Open an assistant message; see `RunEmitter.message`."""
        (message_id,) = await self.send((MessageStart(),))
        writer = _Writer(self, message_id)
        self._writer = writer
        try:
            yield writer
        except asyncio.CancelledError:
            writer.drop()
            raise
        except Exception:
            self._writer = None
            await self.send((*writer.take(), MessageEnd()))
            raise
        finally:
            self._writer = None
        await self.send((*writer.take(), MessageEnd()))

    @asynccontextmanager
    async def tool(self, label: str | None) -> AsyncGenerator[None]:
        """Show a labelled tool call; see `RunEmitter.tool`."""
        if label is None:
            yield
            return
        writer = self._writer
        held = () if writer is None else writer.take()
        ids = await self.send(
            (*held, ToolStart(sanitize(label), in_message=writer is not None))
        )
        try:
            yield
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.send((ToolEnd(ids[-1]),))
            raise
        await self.send((ToolEnd(ids[-1]),))


class SendNowSignal:
    """Tells a steering handler that the user sent queued turns now."""

    def __init__(self) -> None:
        self.steers = False
        self._event = asyncio.Event()

    def set(self) -> None:
        """Ask the handler to take the queued turns."""
        self._event.set()

    async def wait(self) -> None:
        """Mark the handler as steering and wait for the next send now."""
        self.steers = True
        await self._event.wait()
        self._event.clear()
