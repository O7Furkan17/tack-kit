"""What the model adapter tests share: a writer that records, a turn, a body."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2

from tack_kit.turns import HistoryItem, JoinedTurn, TurnInput


class Writer:
    def __init__(self, out: "Emitter") -> None:
        self.out = out

    @property
    def message_id(self) -> str:
        return "m"

    async def write(self, text: str) -> None:
        self.out.texts[-1] += text
        await asyncio.sleep(0)
        if self.out.hold:
            await asyncio.Event().wait()


class Emitter:
    """Collects what a handler writes."""

    def __init__(self, hold: bool = False) -> None:
        self.texts: list[str] = []
        self.hold = hold

    @asynccontextmanager
    async def message(self) -> AsyncGenerator[Writer]:
        self.texts.append("")
        yield Writer(self)

    @asynccontextmanager
    async def tool(self, label: str | None) -> AsyncGenerator[None]:
        del label
        yield

    async def wait_send_now(self) -> None:
        await asyncio.Event().wait()

    async def steer(self) -> tuple[JoinedTurn, ...]:
        return ()


def turn(text: str = "hi", history: tuple[HistoryItem, ...] | None = None) -> TurnInput:
    return TurnInput(
        conversation_id="c1",
        turn_id="t2",
        caller_id="alice",
        scope="main",
        context=None,
        text=text,
        page_context=None,
        joined=(),
        history=history
        if history is not None
        else (HistoryItem(role="user", text=text, turn_id="t2"),),
    )


class Body(httpx2.AsyncByteStream):
    """An SSE body that can stall and that records being closed."""

    def __init__(self, parts: list[bytes], stall: bool = False) -> None:
        self.parts = parts
        self.stall = stall
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self.parts:
            yield part
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


def run(handler: Any, input: TurnInput) -> Emitter:
    out = Emitter()
    asyncio.run(handler(input, out))
    return out
