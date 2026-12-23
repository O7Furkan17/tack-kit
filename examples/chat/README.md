# Example chat

A Python server and a React page that talk to each other. It runs without a
model; point it at Ollama or any OpenAI-compatible server to get real answers.

## Run it

From the repository root, build the packages once and start the server:

```bash
pnpm install && pnpm build
cd examples/chat
uv run --project ../../python --extra openai --with uvicorn uvicorn server:server
```

In a second terminal, start the page and open <http://localhost:5173>:

```bash
cd examples/chat/web && pnpm dev
```

## Choose the model

| Variable   | Default                     | Effect                                                     |
| ---------- | --------------------------- | ---------------------------------------------------------- |
| `MODEL`    | unset: the fake model       | A model name, such as `llama3.2:3b`                        |
| `BASE_URL` | `http://localhost:11434/v1` | The OpenAI-compatible server that runs `MODEL`             |
| `DELAY_MS` | `30`                        | The fake model's pause per word, to try Stop and the queue |

```bash
MODEL=llama3.2:3b uv run --project ../../python --extra openai --with uvicorn uvicorn server:server
```

The server keeps conversations in memory and lets everyone in as one user.
After a restart the page starts a new conversation.
