"""A model that needs no key: it streams a scripted reply."""

import asyncio
import re
from collections.abc import Callable

from tack_kit.turns import RunEmitter, TurnInput


class FakeModel:
    """A turn handler that streams a reply word by word, for demos and tests.

    Args:
        reply: A function of the turn that returns the reply. Defaults to
            `You said: ` and the texts of the turn and of the turns sent with
            it, joined by ` / `.
        delay_ms: The pause before each word.
    """

    def __init__(
        self,
        reply: Callable[[TurnInput], str] | None = None,
        *,
        delay_ms: int = 30,
    ) -> None:
        self._reply = reply or _echo
        self._delay = delay_ms / 1000

    async def __call__(self, turn: TurnInput, out: RunEmitter) -> None:
        """Answer one turn."""
        async with out.message() as message:
            for word in re.findall(r"\S+\s*|\s+", self._reply(turn)):
                if self._delay:
                    await asyncio.sleep(self._delay)
                await message.write(word)


def _echo(turn: TurnInput) -> str:
    texts = [turn.text or "", *(joined.text for joined in turn.joined)]
    return f"You said: {' / '.join(texts)}"
