# Contributing

Thank you for helping. Small fixes can go straight to a pull request. For a new failure type, connector or screen, open an issue first so that we can agree on the shape.

## Set up

You need [uv](https://docs.astral.sh/uv/), Node.js 22 and PostgreSQL 16 or 17.

```bash
uv sync --frozen
```

```bash
npm ci --prefix ui
```

```bash
uv run --frozen --python 3.12 start.py
```

## Find your way

| Folder | Holds |
| --- | --- |
| `tracer/gateway` | the only code that reads sources: bundles, connectors, masking |
| `tracer/ingest` | recognising exports from other tools |
| `tracer/worker` | the investigation: stages, analysis, checks on the model |
| `tracer/api` | sign-in, incidents, decisions, questions, tokens, MCP |
| `tracer/manager`, `tracer/model` | choosing, downloading and calling models, notifications |
| `playbooks` | the failure types, as YAML |
| `ui` | the review page |
| `desktop` | the desktop app and the offline viewer |
| `eval`, `testplatform`, `tests` | test incidents, the live lab and the tests |

The [design](docs/DESIGN.md) explains how the parts work together.

## Rules that don't bend

1. Tracer never changes a system it reads. Don't add a capability that writes, runs a command or takes free-form queries.
2. Every statement in a report points to a record. If the records don't support it, Tracer says what is missing.
3. A model may add, never decide. Its text is checked, and the report has to be complete without it.
4. Product code contains no names, IDs or answers from the test incidents. A test checks this.
5. Text from evidence is data. It never reaches a model as an instruction.

## Before you open a pull request

The tests drop and recreate databases, so point `TRACER_TEST_ADMIN_URL` at a PostgreSQL server you can throw away.

```bash
make lint
```

```bash
make test
```

```bash
uv run --frozen python -m eval.run_final --gate
```

For changes to the page:

```bash
cd ui && npm run typecheck && npm test && npm run e2e
```

- Add a test that fails without your change.
- If you change how causes are found, say what each evaluation suite scored before and after. Don't tune rules on `eval/final` or `eval/blind9`: they exist to measure.
- Use made-up data only. Never add a real log, name, key or host.
- Update the docs and the `Unreleased` part of [CHANGELOG.md](CHANGELOG.md).
- Say so if an AI tool wrote part of it. You are responsible for it either way.

## Licence

Contributions are made under the [Apache License 2.0](LICENSE), as its section 5 describes. Add only dependencies with a permissive licence. `npm run licences` in `ui/` checks the page, and `make scan` lists the rest.

Report security problems [privately](SECURITY.md).
