# tack-kit

**Early alpha.** The API will change, and the only built-in store keeps
conversations in memory, so a restart loses them. Watch the
[repository](https://github.com/O7Furkan17/tack-kit) for the first stable
release.

tack-kit is the server core for streaming chat applications: conversations,
turns, a queue with stop and send now, and a live event stream, as one ASGI
app. The wire contract is described in
[`contract/CONTRACT.md`](https://github.com/O7Furkan17/tack-kit/blob/main/contract/CONTRACT.md).

## Quick start

Answer with a local model through [Ollama](https://ollama.com)
(`ollama pull llama3.2:3b`), or with any server that speaks OpenAI's Chat
Completions API:

```bash
pip install "tack-kit[openai]" uvicorn
```

```python
# app.py
from tack_kit.adapters import OpenAIChat
from tack_kit.hooks import Caller, Headers
from tack_kit.server import ChatServer


async def authenticate(headers: Headers) -> Caller | None:
    # Replace with your own check: this lets everyone in as one user.
    return Caller("demo")


server = ChatServer(
    OpenAIChat("llama3.2:3b", base_url="http://localhost:11434/v1"),
    authenticate=authenticate,
)
```

```bash
uvicorn app:server
```

For OpenAI itself, pass an OpenAI model name, leave out `base_url` and set
`OPENAI_API_KEY`. To try the
server without a model, use `FakeModel()` from `tack_kit.adapters`.

Claude and Gemini have adapters of their own, each in its extra:

| Adapter                               | Install                             | Credentials                              |
| ------------------------------------- | ----------------------------------- | ---------------------------------------- |
| `ClaudeChat("claude-opus-5-6")`       | `pip install "tack-kit[anthropic]"` | `ANTHROPIC_API_KEY`, or `ant auth login` |
| `GeminiChat("gemini-3.5-flash-lite")` | `pip install "tack-kit[gemini]"`    | `GEMINI_API_KEY` or `GOOGLE_API_KEY`     |

## License

[MIT](https://github.com/O7Furkan17/tack-kit/blob/main/LICENSE)
