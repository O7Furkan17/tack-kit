# Agent guide

Instructions for coding agents working in this repository. Human contributors
follow the same rules in [CONTRIBUTING.md](CONTRIBUTING.md).

## Layout

- `contract/`: the wire contract. `CONTRACT.md` is the specification.
  `schema/` and `fixtures/` are generated from the Python models and must not
  be edited by hand; both sides replay the fixtures in tests. `vendor/ag-ui/`
  is an unmodified copy of the AG-UI schema.
- `python/`: the server core (`src/tack_kit/`).
- `typescript/core`, `typescript/client`, `typescript/react`: the npm
  packages. `client` depends on `core`; `react` depends on both.

## Checks

Run these before you finish a change. All of them must pass.

```bash
pnpm format:check && pnpm lint && pnpm typecheck && pnpm test && pnpm build
pnpm contract:check
cd python && uv run ruff format --check && uv run ruff check && uv run pyright && uv run pytest
```

## Rules

- English only, in code, comments, commit messages and documentation.
- Keep the repository free of plans, design notes, decision logs and
  references to private projects.
- TypeScript: named exports only. Exported functions declare their parameter
  and return types (ESLint enforces both).
- Every public API has a short TSDoc comment or Google-style docstring.
- Comment only where the code cannot be understood without looking elsewhere,
  in a line or two that says why, not what. No commented-out code
  and no `TODO` without an issue link.
- A change to the wire contract updates the Python models, the generated
  schema, the TypeScript types and the fixtures in the same pull request.
  `pnpm contract:generate` regenerates the schema,
  `typescript/core/src/contract.gen.ts` and the recorded fixtures from the
  models. The behaviour rules live in `contract/CONTRACT.md`.
- Tests go in the package's `tests/{unit,integration,contract}` folder. Write
  only tests that protect user-visible behaviour or the contract.
- Pull request titles follow Conventional Commits with one of the scopes listed
  in CONTRIBUTING.md.

## Method

- Check before you rely on it. Read the installed version's types, README or
  changelog before you use a dependency's API, and prefer something the pinned
  runtimes already provide over new code or a new dependency.
- Contract first. A behaviour the contract does not state is decided in
  `contract/CONTRACT.md` and pinned by a fixture in the same change. Expected
  reader results in fixtures are written by hand, never produced by a reader.
- Prove each new test. Break the rule it protects once and watch the test
  fail.
- Write a code point in a pattern as an escape (`\u00A0`), never as the
  invisible character itself.
