"""The example chat's server.

Answers with `FakeModel` unless `MODEL` names a model. `PROVIDER` picks who
answers: `openai` (the default) asks an OpenAI-compatible server at
`BASE_URL`, Ollama's address by default; `anthropic` asks Claude and `gemini`
asks Gemini, each at its provider unless `BASE_URL` is set. `DELAY_MS` slows
the fake model's words, to try Stop and the queue.
"""

import os

from tack_kit.adapters import ClaudeChat, FakeModel, GeminiChat, OpenAIChat
from tack_kit.hooks import Caller, Headers
from tack_kit.server import ChatServer
from tack_kit.turns import TurnHandler


async def authenticate(headers: Headers) -> Caller | None:
    """Let everyone in as one user; replace this before serving anyone else."""
    return Caller("demo")


def pick() -> TurnHandler:
    """The handler the environment asks for."""
    model = os.environ.get("MODEL")
    base_url = os.environ.get("BASE_URL")
    provider = os.environ.get("PROVIDER", "openai")
    if provider not in ("openai", "anthropic", "gemini"):
        raise SystemExit(f"PROVIDER must be openai, anthropic or gemini, not {provider}")
    match provider:
        case _ if not model:
            return FakeModel(delay_ms=int(os.environ.get("DELAY_MS", "30")))
        case "anthropic":
            return ClaudeChat(model, base_url=base_url)
        case "gemini":
            return GeminiChat(model, base_url=base_url)
        case _:
            return OpenAIChat(model, base_url=base_url or "http://localhost:11434/v1")


server = ChatServer(pick(), authenticate=authenticate)
