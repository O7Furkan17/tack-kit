"""The example chat's server.

Answers with `FakeModel` unless `MODEL` names a model, which is then asked
through `BASE_URL` (Ollama's address by default). `DELAY_MS` slows the fake
model's words, to try Stop and the queue.
"""

import os

from tack_kit.adapters import FakeModel, OpenAIChat
from tack_kit.hooks import Caller, Headers
from tack_kit.server import ChatServer


async def authenticate(headers: Headers) -> Caller | None:
    """Let everyone in as one user; replace this before serving anyone else."""
    return Caller("demo")


model = os.environ.get("MODEL")
handler = (
    OpenAIChat(model, base_url=os.environ.get("BASE_URL", "http://localhost:11434/v1"))
    if model
    else FakeModel(delay_ms=int(os.environ.get("DELAY_MS", "30")))
)

server = ChatServer(handler, authenticate=authenticate)
