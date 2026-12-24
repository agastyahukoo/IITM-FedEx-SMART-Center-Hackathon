# Tracer guide

Start with the [README](../README.md) to get the app running. Come here when you need the details.

- [Using the review page](#using-the-review-page)
- [Using your own evidence](#using-your-own-evidence)
- [What you get back](#what-you-get-back)
- [Settings](#settings)
- [Receiving alerts](#receiving-alerts)
- [Changing the AI model](#changing-the-ai-model)
- [Adding a failure type](#adding-a-failure-type)
- [Running the tests](#running-the-tests)
- [Credits](#credits)

## Using the review page

The first screen of an incident says what broke, why, what should change and how sure Tracer is. The tabs show the details behind it, including the evidence, the other causes it considered and every step it took.

At the bottom, choose one:

- **Approve** records that you agree. Nothing is applied for you.
- **Reject** needs a reason.
- **Request more investigation** needs a question, and starts a follow-up run.

If the report changes while you are deciding, Tracer refuses the decision and reloads the page.

## Using your own evidence

Put your files in one folder and run:

```bash
uv run --frozen --python 3.12 start.py --bundle path/to/folder
```

Add `--milestone 1` for a diagnosis without a proposed fix, or `--model local` to use the local AI model.

**You don't need to rename or convert anything.** Tracer recognises files by their contents:

- Cloud Logging exports and plain-text logs
- BigQuery job history
- Airflow or Composer task runs
- `git log` output
- CSV, JSON, YAML and Markdown tables with clear column names
- before and after copies of a config file
- SQL, Python, Java and Scala source files

Files over 8 MB, archives and files that look like an answer key are skipped, and the report says so.

### Tracer's own format

For full control, add a `manifest.json` and use the file names below. Everything except `manifest.json` and `alerts.json` is optional. The [minimal example](examples/minimal) is the easiest place to start.

The manifest needs `schema` (always `tracer-bundle/1`), `scenario_id`, `environment`, `project`, `data_cutoff` and `primary_alert`.

| File | List name | What it holds |
|---|---|---|
| `alerts.json` | `alerts` | the warning to investigate |
| `pipeline_runs.json` | `runs` | task runs, their status and errors |
| `lineage.json` | `edges` | what feeds what |
| `catalog.json` | `assets` | tables, tasks, owners and how critical they are |
| `deployments.json` | `deployments` | releases, setting changes and access changes |
| `schema_snapshots.json` | `snapshots` | table columns at a point in time |
| `contracts.json` | `contracts` | agreed field names, types, units and scales |
| `warehouse_jobs.json` | `jobs` | warehouse queries and their errors |
| `batch_manifests.json` | `manifests` | what arrived in each batch |
| `metrics.json` | `samples` | row counts, null rates and other measurements |
| `freshness.json` | `samples` | when each table was last updated |
| `policy.json` | `policies`, `maintenance` | delivery deadlines and planned maintenance |
| `consumers.json` | `consumers` | dashboards and reports that use the data |
| `api_attempts.jsonl` | one record per line | service calls and their results |
| `service_health.json` | `events` | cloud provider incidents |
| `quota.json` | `quotas` | limits and usage |
| `history.json` | `incidents` | past incidents |

The exact fields are in [the mapping file](../config/source_mappings/tracer-bundle_1.toml). To support a format of your own, copy that file and name your fields in it.

Three tips for better answers:

- Include at least one successful run from before the failure, so Tracer has something to compare with.
- Include lineage. Without it, Tracer checks only the thing that raised the alert.
- For a renamed field, describe the type, unit, scale and null rule of both the old and new fields in `contracts.json`. Tracer suggests the rename only when all four match.

## What you get back

| File | What it is |
|---|---|
| `report.html` | the report to read |
| `package.json` | the same report for other programs, described by [this schema](../schemas/approval_package.schema.json) |
| `trace.ndjson` | every step taken, one per line |
| `usage.json` | time, tokens, tool calls and memory used |

See a [finished report](example/report.html) and a [run that used the AI model](example-model/report.html).

Where to find each part in `package.json`:

| You want | Look in |
|---|---|
| Is it a real problem? | `observation.verdict`, `observation.alerts` |
| How serious is it? | `observation.severity`, `investigation.impact` |
| What failed first? | `observation.locations` |
| What type of failure is it? | `diagnosis.failure_class` |
| Why did it fail? | `diagnosis.root_cause_statement`, `diagnosis.claims`, `diagnosis.causal_links` |
| How sure is Tracer? | `diagnosis.cause_grade`, `diagnosis.grade_reasons` |
| What is still unknown? | `diagnosis.missing_checks`, `diagnosis.open_questions`, `investigation.coverage_gaps` |
| What else was considered? | `investigation.hypotheses` |
| What happened when? | `investigation.timeline` |
| What depends on what? | `investigation.dependencies` |
| Where is the proof? | `evidence.records`, `evidence.derivations` |
| What should change? | `recommendation.description`, `recommendation.target`, `recommendation.proposed_change` |
| What could go wrong? | `recommendation.risks`, `recommendation.prerequisites`, `recommendation.affected_components` |
| How do I check or undo it? | `recommendation.validation`, `recommendation.stop_conditions`, `recommendation.rollback` |
| Was it approved? | `review.decision_state` |

IDs that start with `E` are evidence, `D` calculations, `C` claims and `H` possible causes.

## Settings

For the Docker setup, copy `.env.example` to `.env` and change what you need:

| Setting | What it does |
|---|---|
| `TRACER_MILESTONE` | `1` for diagnosis only, `2` to include a proposed fix (default) |
| `DEMO_REVIEWER`, `ADMIN_ACCOUNT` | sign-in details, written as `name:password` |
| `MONITOR_INTERVAL_S` | how often to look for new problems, in seconds; `0` turns this off |
| `SOURCES_DIR` | the folder to read evidence from |
| `OFFLINE` | `true` turns off model downloads |

Before letting anyone else reach the app, change every password, token and secret in `.env`. Tracer refuses to start with the defaults if it can be reached from other machines. When you serve it over HTTPS, also set `TRACER_SECURE_COOKIES=true` for the `api` service in [compose.yaml](../compose.yaml).

Other settings, such as time and token limits, are in `config/tracer.toml`.

## Receiving alerts

Monitoring tools can send alerts to `POST /api/v1/alerts`. Each request needs two headers:

- `X-Tracer-Timestamp`: the current UTC time in ISO 8601 format
- `X-Tracer-Signature`: the HMAC-SHA256 of the timestamp, a dot and the request body, using `WEBHOOK_SECRET`

`tools/send_alert.py` does this for you. With the Docker app running and `WEBHOOK_SECRET` set in your terminal, try:

```bash
make live-sources
```

```bash
make alert ALERT=eval/live_example/alert.json
```

## Changing the AI model

Run `make up-setup` and sign in as the administrator. A short setup page checks your computer, suggests models that fit, then downloads and tests the one you pick. Tracer won't use a model until it passes the test. An administrator can change models but cannot approve reports.

## Adding a failure type

1. Copy `playbooks/_template.yaml` and give it a new name.
2. Describe how the failure happens, what must be seen and what would rule it out. Use the observations in `tracer/worker/analysis/facts.py`, or add a small function for a new one.
3. List the records to check and the kinds of fix allowed.
4. Run `make validate-playbooks`, then add a test incident.

`tests/test_temporary_playbook.py` shows a complete example. Don't put real table or service names in a playbook.

## Running the tests

The tests need a PostgreSQL server you can throw away, because they drop and recreate databases. Check `TRACER_TEST_ADMIN_URL` first, then run:

```bash
make test
```

## Credits

**Our own work:** the investigation method, playbooks, confidence rules, file importer, read-only gateway, prompts, review page, parcel system, test incidents and evaluation code. All incident data is made up.

**Tools used to build it:** Claude Code helped with the code, tests, documents, slides and demo video. OpenAI Codex helped with review, tests, code changes and packaging. Tracer does not use either one when it runs.

**Open-source software:**

| Used for | Software | Licence |
|---|---|---|
| Running the stages | LangGraph | MIT |
| Web service and data checks | FastAPI, Pydantic | MIT |
| Storage | PostgreSQL | PostgreSQL Licence |
| Database access | SQLAlchemy, Alembic | MIT |
| Database driver | psycopg (unmodified) | LGPL-3.0 |
| Reading SQL and lineage | sqlglot, NetworkX | MIT, BSD-3-Clause |
| Finding personal data | Presidio, spaCy, en_core_web_lg | MIT |
| Finding secrets | detect-secrets | Apache-2.0 |
| Review page | React, Radix UI, Vite, Lucide | MIT, ISC |
| Model logos | @lobehub/icons-static-svg | MIT |
| Local AI model | Qwen3 by Alibaba Cloud | Apache-2.0 |
| Running the model | Ollama | MIT |
| Browser tests | Playwright | Apache-2.0 |

Exact versions of everything are in `uv.lock` and `ui/package-lock.json`. Model names and logos belong to their owners, who do not endorse this project.
