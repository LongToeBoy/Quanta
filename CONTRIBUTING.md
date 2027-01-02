# Contributing to QUANTA

Start with the [README](README.md) and [architecture notes](docs/ARCHITECTURE.md). For a new node, prefer an independent extension and use the [public SDK](docs/EXTENSION_DEVELOPMENT.md). Keep domain-specific functionality out of the core.

## Local checks

Run from the checkout root:

```sh
uv sync --locked --python 3.13 --extra server --extra dev
uv run --no-sync pytest -q
npm --prefix frontend ci
npm --prefix frontend run build
```

For UI development, start `uv run --no-sync quanta serve`, then run `npm --prefix frontend run dev` in another shell. The Vite dev server proxies the API to the local backend.

Discuss changes to the workflow schema, execution semantics or public SDK before implementing them. In a pull request, describe observable behavior, include a regression test for a bug, and update docs when a public contract changes. If dependency declarations change, commit the updated lockfile. Keep local state, credentials, private extensions and personal workflows out of patches. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).


AI coding agents: start with [AGENTS.md](AGENTS.md) (repository map, invariants, commands, test selection).
