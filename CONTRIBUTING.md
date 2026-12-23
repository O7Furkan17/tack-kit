# Contributing to tack-kit

Thank you for your interest in improving tack-kit. This guide covers the
setup, the workflow and the rules every change follows.

## Prerequisites

- Node.js 22.12 or later (the repository pins 24 in `.node-version`)
- pnpm 11 (`packageManager` in `package.json`)
- uv, which installs the Python version the project needs

## Setup

```bash
pnpm install
cd python && uv sync
```

## Commands

TypeScript, from the repository root:

| Command             | What it does                    |
| ------------------- | ------------------------------- |
| `pnpm format:check` | Checks formatting with Prettier |
| `pnpm lint`         | Lints with ESLint               |
| `pnpm typecheck`    | Type-checks every package       |
| `pnpm test`         | Runs every test project         |
| `pnpm build`        | Builds every package            |
| `pnpm publint`      | Checks the built packages       |

The wire contract, from the repository root (needs both uv and pnpm):

| Command                  | What it does                                                                   |
| ------------------------ | ------------------------------------------------------------------------------ |
| `pnpm contract:generate` | Regenerates the JSON Schema, the TypeScript types and the golden fixtures      |
| `pnpm contract:check`    | Fails if the schema, the types or the fixtures are out of date with the models |

Python, from `python/`:

| Command                      | What it does               |
| ---------------------------- | -------------------------- |
| `uv run ruff format --check` | Checks formatting          |
| `uv run ruff check`          | Lints                      |
| `uv run pyright`             | Type-checks in strict mode |
| `uv run pytest`              | Runs the tests             |

## Branches and pull requests

- `main` holds released code. `dev` is the integration branch.
- Branch from `dev` and open the pull request against `dev`.
- Pull requests are merged with a merge commit, so every commit of the branch
  lands on `dev` as it was written.
- `main` takes pull requests from `dev` only, merged once the checks pass.

## Commit messages

Commit messages and pull request titles follow
[Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/); CI
checks the titles:

```
feat(client): resume the stream from the last sequence number
fix(react): keep the composer focused after sending
```

Scopes: `contract`, `python`, `core`, `client`, `react`, `examples`, `ci`,
`deps`, `deps-dev`, `docs`, `repo`. A breaking change adds `!` after the
scope. Dependabot uses `deps-dev` for development dependencies.

## Code style

Formatting and most rules are enforced by tooling. The rest:

- English only, in code, comments, commits and documentation.
- TypeScript: named exports only; explicit types on everything exported;
  kebab-case file names; `PascalCase` for types and components, `camelCase` for
  values and functions, `UPPER_SNAKE_CASE` for constants.
- Python: full type annotations; Google-style docstrings.

## Comments

- Document every public API briefly, in one or two sentences where possible:
  TSDoc in TypeScript, Google-style docstrings in Python. Describe a parameter,
  field or return value only when its name and type do not explain it.
- Write an inline comment only when the code cannot be understood without
  looking elsewhere. Keep it to a line or two that says why, or points to the
  rule, such as `CONTRACT.md §7.4`.
- Do not commit commented-out code, author or date notes, or a `TODO` without
  a link to an issue.
- Write comments as full sentences.

## Tests

Each package keeps its tests in `tests/`, grouped by kind:

| Folder         | Covers                                                                  |
| -------------- | ----------------------------------------------------------------------- |
| `unit/`        | Pure logic through its public API                                       |
| `integration/` | Real parts working together; fakes only at the network, model and clock |
| `contract/`    | Replays the shared fixtures in `contract/fixtures/`                     |
| `support/`     | Shared helpers, fakes and builders; holds no tests                      |

Write a test when it protects behaviour a user relies on or the wire
contract. Do not test types, trivial accessors or framework behaviour, and do
not use markup snapshots. A bug fix comes with one test that fails without it.

## Reporting security issues

See [SECURITY.md](SECURITY.md).
