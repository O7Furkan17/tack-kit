# Example chat

A Python server and a React page that talk to each other. It runs without a
model; point it at Ollama, any OpenAI-compatible server, Claude or Gemini to
get real answers.

## Run it

From the repository root, build the packages once and start the server:

```bash
pnpm install && pnpm build
cd examples/chat
uv run --project ../../python --all-extras --with uvicorn uvicorn server:server
```

In a second terminal, start the page and open <http://localhost:5173>:

```bash
cd examples/chat/web && pnpm dev
```

## Choose the model

| Variable   | Default                                            | Effect                                                     |
| ---------- | -------------------------------------------------- | ---------------------------------------------------------- |
| `MODEL`    | unset: the fake model                              | A model name, such as `llama3.2:3b`                        |
| `PROVIDER` | `openai`                                           | `openai`, `anthropic` or `gemini`: who runs `MODEL`        |
| `BASE_URL` | Ollama's address for `openai`; else the provider's | The server that runs `MODEL`                               |
| `DELAY_MS` | `30`                                               | The fake model's pause per word, to try Stop and the queue |

```bash
MODEL=llama3.2:3b uv run --project ../../python --all-extras --with uvicorn uvicorn server:server
PROVIDER=anthropic MODEL=claude-opus-5-6 uv run --project ../../python --all-extras --with uvicorn uvicorn server:server
```

Claude reads `ANTHROPIC_API_KEY` or an `ant auth login` sign-in
([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart));
Gemini reads `GEMINI_API_KEY` or `GOOGLE_API_KEY`.

The server keeps conversations in memory and lets everyone in as one user.
After a restart the page starts a new conversation.
