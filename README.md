# Tracer

**Find out why a data pipeline failed, with the proof next to every statement.**

[![ci](https://github.com/agastyahukoo/iitm-fedex-smart-center-hackathon/actions/workflows/ci.yml/badge.svg)](https://github.com/agastyahukoo/iitm-fedex-smart-center-hackathon/actions/workflows/ci.yml)
[![Licence: Apache 2.0](https://img.shields.io/badge/licence-Apache_2.0-blue)](LICENSE)

![An incident in Tracer: the cause, the proposed one-line change and what to settle before deciding](docs/example/review.png)

Tracer notices that a table is late or wrong, reads the logs, runs, schemas, releases and code around it, and explains what failed first and why. If the records support a small fix, it proposes one and tries it on made-up rows. You decide. Tracer never changes anything itself.

- **Works without AI.** Fixed rules find the cause in seconds and give the same result every time.
- **Better with the AI you choose.** A model on your computer, llama.cpp, vLLM, Claude Code, Codex or an API key adds leads where the rules are stuck and replies to questions about an incident.
- **Honest about doubt.** Each statement opens the record behind it. When something is unknown, Tracer says what would settle it.
- **Private by default.** It masks secrets and personal details, and refuses every outside address you haven't allowed.
- **Reads what you have.** Exports from Airflow, BigQuery, Cloud Logging, dbt and Git, tables and configuration files need no conversion, and [11 kinds of source](docs/enterprise/sources.md#connect-a-source) can be connected read-only.

## Try it

Install [uv](https://docs.astral.sh/uv/), Node.js 22, and PostgreSQL 16 or 17. From this folder, run:

```bash
uv run --frozen --python 3.12 start.py
```

1. Open [Tracer](http://127.0.0.1:8080) and sign in with the credentials printed in your terminal.
2. Choose **Run a recorded case** and start **Renamed field with an agreed meaning**. The result takes a few seconds.
3. To see Tracer notice a failure by itself, type `break rename_field booking-api` at the `lab>` prompt, then open the new incident.
4. Open **Change**, then **Code**, to edit the suggested fix and test your version.
5. Type `quit` to stop.

To investigate your own files, add a folder of exports:

```bash
uv run --frozen --python 3.12 start.py --bundle path/to/exports
```

## Other ways to start

| Where | Command |
| --- | --- |
| Windows or a Mac, as an installed app | [Tracer for the desktop](desktop/app/README.md) |
| Windows demo | `.\Demo-Tracer.cmd` |
| Linux or macOS demo | `bash verify-tracer.sh --demo` |
| Docker without a graphics card | `make up CPU=1` |
| A server for your organisation | [Running Tracer in an organisation](docs/enterprise/README.md) |

## Choose your AI, or none

![The model page: a model in use, a search field and models that fit the computer](docs/example/models.png)

The setup window asks once, and **Models** changes it at any time. Search for a model, choose **Get**, and Tracer downloads and tests it. The desktop app needs nothing else for this. Claude and OpenAI work with the plan you have or with an API key. The [guide](docs/GUIDE.md#choosing-an-ai) says which one suits which computer.

## How well does it work?

All incidents in this repository are made up, by the same people who wrote the rules. Each suite was scored once before we fixed what it found:

| Suite | First run | After fixes |
| --- | ---: | ---: |
| 14 incidents that we didn't open while we reworked the rules: everything right | 12 | 14 |
| 36 frozen incidents, rules only: cause found, of the 27 that have one | 25 | 27 |
| High confidence in a wrong cause | 0 | 0 |
| 35 live breaks of a running system: cause found | 23 | 35 |

The [design](docs/DESIGN.md#8-results) has the rest, and the [limits](docs/DESIGN.md#9-limits). No connector has read a real account yet, no customer has used Tracer, and nobody outside the project has tested its security. The [roadmap](ROADMAP.md) starts there.

## Learn more

- [Guide](docs/GUIDE.md): the review page, your own evidence, AI, domains, notifications
- [Design](docs/DESIGN.md): how an investigation works
- [Contributing](CONTRIBUTING.md), [code of conduct](CODE_OF_CONDUCT.md) and [changes](CHANGELOG.md)
- [Security policy](SECURITY.md)

Tracer is free software under the [Apache License 2.0](LICENSE).
