# tack-kit

Reusable building blocks for streaming chat applications.

Every chatbot needs the same core: conversations, live streaming, a timeline,
a message box. tack-kit provides that core once, so each new chatbot only
writes what makes it different: its prompts, its tools and its UI cards.

## Packages

| Path                | Package            | Purpose                                                         |
| ------------------- | ------------------ | --------------------------------------------------------------- |
| `typescript/core`   | `@tack-kit/core`   | Event model and timeline reducer, with no runtime dependencies  |
| `typescript/client` | `@tack-kit/client` | HTTP and streaming client for the chat server                   |
| `typescript/react`  | `@tack-kit/react`  | Ready-made chat components and hooks for React                  |
| `python`            | `tack-kit`         | Server core: conversations, turns, streaming and the agent loop |

## Status

tack-kit is in early development. The wire contract (`contract/`),
`@tack-kit/core` and `@tack-kit/client` are written and tested. The Python
package serves the HTTP routes and the event stream, keeps conversations in
memory and answers with a model through OpenAI-compatible servers (local ones
included), Claude or Gemini. `@tack-kit/react` comes next. Python releases are early alphas.
Nothing is on npm yet.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
