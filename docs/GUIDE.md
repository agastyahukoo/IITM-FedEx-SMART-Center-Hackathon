# Tracer guide

Start with the [README](../README.md) to get the app running. Come here when you need the details.

- [Using the review page](#using-the-review-page)
- [Using your own evidence](#using-your-own-evidence)
- [What you get back](#what-you-get-back)
- [Settings](#settings)
- [Receiving alerts](#receiving-alerts)
- [Choosing an AI](#choosing-an-ai)
- [Allowing domains](#allowing-domains)
- [Notifications and other tools](#notifications-and-other-tools)
- [Adding a failure type](#adding-a-failure-type)
- [Running the tests](#running-the-tests)
- [The desktop app](#the-desktop-app)
- [Showing recorded cases offline](#showing-recorded-cases-offline)
- [Credits](#credits)

## Using the review page

**Incidents** lists what Tracer has investigated, each with its cause in one line and the most urgent first. Press `Ctrl K`, or `⌘ K` on a Mac, to search incidents and pages from anywhere, and `Ctrl B` or `⌘ B` to fold the sidebar. It folds to a strip of icons on Windows and out of sight on a Mac. A short **Get started** panel shows the first steps until you have done them or hidden it. **Recorded cases** holds saved evidence from past failures: choose **Investigate** to watch a full investigation. **Report a problem** starts one from your own description.

The top of an incident names the failed component, its severity and one line of facts. **Details** holds the rest: times, owners, grades and identifiers. There are two confidence grades, one for the cause and one for the advice. Below are the tabs:

| Tab | What it answers |
|---|---|
| Overview | why it failed, the proposed change or the question that is still open, the strongest objection, what to settle first and who is affected |
| Change: Code | the whole file that failed, the proposed change in place, the records behind it, and an editor for your own draft |
| Change: Risks & checks | the change, its trial run, its conditions, what to check before and after, when to stop and how to undo it |
| Investigation | what happened in order, every explanation that was tested, every record, and how the failure travelled |
| AI & activity | what the model did, what the rules would have chosen, what was rejected, the time and tokens used, and every step in order |

A code such as **E12** opens the source record behind a statement. Where there are several, choose **records** to list them. Each opens with its time, its revision and the claims that use it.

![The code view: the whole file with the proposed line, and the records behind it](example/change.png)

**Code**, under the Change tab, shows the file as Tracer read it, not a snippet. Switch between the proposed change and the version that failed, which marks the failing line. Type in the editor to make your own draft, then:

- **Test on made-up rows** runs the draft against the healthy version, and says whether it fails, returns something else or returns the same output. It works for whole SQL query files.
- **Save patch** downloads the draft as a patch file that you can apply with your own tools.
- **Reset** goes back to Tracer's proposal.

A draft stays in your browser tab until you close it or sign out. Tracer doesn't store it, never writes to your repository, and records an approval against its own proposal, not your draft. If the export held only part of a file, the tab says which lines it has.

**Ask about this incident**, on the Overview tab, replies from the records of this incident only. The sentences it shows cite records you can open. Without an AI model it finds the records that fit your question best.

**Leads** appear when the rules found no cause and a model is in use. Each names one thing to look at next and cites the records behind it. A lead is never a conclusion.

**Challenge this fix** shows what a proposed change rests on. Leave out one source that Tracer read, and it works the decision out again from the records that are left, next to the original. It reads nothing new, uses no model and cannot be approved or saved. If a change can't be weighed this way, the page says why.

**Rehearsal**, on the Risks & checks tab, shows what happened when Tracer tried an edited query on made-up rows: before the failure, as it failed, and with the change. It tests the text of the query, not your real data.

**Catch it next time**, on the same tab, names one check that would have caught the incident earlier, and when it would have fired. Tracer doesn't set it up for you.

**Settings > Appearance** changes the accent colour, the background, the size of the interface and the text, the corners and the animations.

**Settings > Setup demo** shows the first setup again, for showing Tracer to other people. Its download and test are played in a few seconds, and nothing is saved.

Under **Share**, **Copy handover** copies a short summary in plain text for a chat or a ticket. The other items download the report as a page, Markdown or JSON.

Then choose one:

- **Approve recommendation** records that you agree with a proposed change. When no change is proposed, the button is **Accept assessment**. Nothing is applied for you, and neither one says that the incident is resolved. Tracer refuses the approval if the change couldn't be tried or the trial failed, and says why.
- **Reject** needs a reason.
- **Request more evidence** needs a question, and starts a follow-up run. The new revision says whether it read the same evidence again or received new evidence, and what changed. The earlier revision stays as it was.

If the report changes while you are deciding, Tracer refuses the decision and reloads the page.

## Using your own evidence

Put your files in one folder and run:

```bash
uv run --frozen --python 3.12 start.py --bundle path/to/folder
```

Add `--milestone 1` for a diagnosis without a proposed fix, or `--model local` to use the local AI model.

**You don't need to rename or convert anything.** Tracer recognises files by their contents:

- Cloud Logging exports and plain-text logs
- BigQuery job history, from `INFORMATION_SCHEMA` or the Jobs API
- Airflow or Composer task runs, and dbt results, which are joined to the task that ran them
- `git log` output
- CSV, JSON, YAML and Markdown tables with clear column names
- before and after copies of a config file, with endings such as `.before`, `.old` or `.bak`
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

Four tips for better answers:

- Include at least one successful run from before the failure, so Tracer has something to compare with.
- Include lineage. Without it, Tracer checks only the thing that raised the alert.
- Give `row_count` or `byte_count` for each batch in `batch_manifests.json`, so Tracer can see a jump in size.
- For a renamed field, describe the type, unit, scale and null rule of both the old and new fields in `contracts.json`, and declare that they mean the same.

### Declaring that a renamed field means the same

| In the new field of the contract | What it tells Tracer |
|---|---|
| `replaces` | which field it took the place of; this says nothing about its meaning |
| `equivalent_to` | the owner declares, in this contract version, that both fields mean the same |
| `metric_definition`, `tax_treatment`, `refund_treatment`, `gross_net`, `grain`, `time_basis` and similar | the definition itself; give it for both fields |
| `business_rules` | named rules, nested if needed, such as `{"includes_freight": false, "grain": "shipment"}`; give them for both fields |
| `reconciliation` | values for the same keys, as `[{"key": "order-1", "old": 9200, "new": 9200}]` |

| The records | What Tracer does |
|---|---|
| declare the fields equivalent, or give both the same `metric_definition`, and nothing contradicts it | proposes the edit, with High confidence if the cause is High too |
| name the replacement only, or carry a remark that Tracer can't read | proposes the edit with Medium confidence, and the owner has to confirm the meaning before it is applied |
| differ in any property, business rule, sampled value, description or part of a note | keeps the diagnosis, proposes no edit and asks for an approved mapping |
| hold a sampled row that can't be compared, such as one with a missing or unreadable value | proposes no edit until the row is complete |

A note is never used as proof, even one that says nothing changed. It can only stop an edit. Tracer reads each part of a note on its own, so "both use USD cents, but the new one includes freight" stops the edit.

To see the difference, run these two folders. They hold the same incident and differ in one definition in `contracts.json`. The first ends in a one-line edit. The second gives the same diagnosis, proposes no edit and asks the owner for a mapping.

```bash
uv run --frozen --python 3.12 start.py --bundle docs/examples/renamed_field
```

```bash
uv run --frozen --python 3.12 start.py --bundle docs/examples/renamed_field_new_meaning
```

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
| Was the change tried? | `recommendation.rehearsal` |
| What would have caught it earlier? | `prevention` |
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
| `ALLOWED_DOMAINS` | [domains Tracer may reach](#allowing-domains) besides the services it knows |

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

## Choosing an AI

Tracer finds causes with fixed rules, so an AI is optional. With one, Tracer also suggests leads where the rules are stuck and replies to questions about an incident. It asks the model only where the rules leave something open, so most investigations take as long as they do without it.

![The setup window: on this computer, Claude, OpenAI, Ollama Cloud, a model server or rules only](example/setup.png)

The setup window offers every choice below, and **Models** changes it later. Tracer uses a model only after it passes a short test. An administrator can change models but cannot approve reports.

| Choice | Good for | Needs | Your records go to |
|---|---|---|---|
| On this computer | most people | [Ollama](https://ollama.com), which is part of the desktop app | nobody |
| llama.cpp | a computer with no graphics card, or any GGUF file | `llama-server` | nobody, if you run it yourself |
| vLLM | a team with an NVIDIA card: it handles many requests at once | a Linux server | nobody, if you run it yourself |
| LM Studio, SGLang, LocalAI and others | anything that speaks the OpenAI chat format | that server | the server |
| Claude or OpenAI with your plan | people who already pay for one | Claude Code or Codex, installed and signed in | Anthropic or OpenAI |
| Claude, OpenAI or Ollama Cloud with an API key | the strongest models, billed for each use | a key | that service |
| Rules only | sealed networks, or no wish for AI | nothing | nobody |

Whatever you choose, records are masked first, and the model can't raise a confidence grade, change a proposed edit or approve anything.

### Download a model

Open **Models** and choose **Search for a model**. The list covers Tracer's own choices, the Ollama library and GGUF models on Hugging Face, and the filters narrow it by library, size and what runs on this computer. Each model shows its versions, with the best one for this computer first. **Get** downloads it, and Tracer tests it before it can be used.

A model stays in memory for a while after its last reply. **Eject** gives the memory back at once, and the model loads again when it is needed.

| Free memory, or graphics memory | A model that fits |
|---|---|
| 4 to 6 GB | Qwen3 4B |
| 7 to 10 GB | Qwen3 8B |
| 12 to 16 GB | Qwen3 14B |
| more | search for a larger one |

Without a graphics card, choose the smallest one that passes the test. Speed then depends on memory bandwidth, not on the number of cores.

### llama.cpp, vLLM and other servers

Start your server and add its address under **Models > Model servers**. Tracer finds out what it is, which models it serves and how much text fits.

```bash
llama-server -m qwen3-8b-q4_k_m.gguf --port 8080 --ctx-size 16384 --jinja
```

```bash
vllm serve Qwen/Qwen3-8B-AWQ --port 8000 --max-model-len 16384
```

Each conversation needs a context of at least 8,192 tokens; Tracer warns you if it is smaller. With llama.cpp, `--parallel N` splits the context between N conversations, so multiply `--ctx-size` by N. A server on another computer has to be on the [allowed domains](#allowing-domains). Use HTTPS for it, or keep it on a network you trust.

In Docker, two extra files start the server for you. The first line of each file shows the command.

| File | Starts |
|---|---|
| [compose.llamacpp.yaml](../compose.llamacpp.yaml) | llama.cpp on the processor, with a GGUF file you already have |
| [compose.vllm.yaml](../compose.vllm.yaml) | vLLM on an NVIDIA card. It downloads the model once |

### Your Claude or ChatGPT plan

Tracer reaches your plan through Claude Code or Codex. It finds the copy on your computer and uses its sign-in, so there is no key to paste. It starts one short process for each question, in an empty folder, with every tool, plugin and hook switched off. The program gets the masked text and nothing else. Your plan's limits apply.

This works in the desktop app and with `start.py`. The Docker setups can't see programs on your computer, so use an API key there.

### API keys

| Service | Contacts |
|---|---|
| Claude | api.anthropic.com |
| OpenAI | api.openai.com |
| Ollama Cloud | ollama.com |

Keys are encrypted with `CONNECTION_KEY`, which the desktop app creates for you. Elsewhere, set `TRACER_CONNECTION_KEY` to a long random value for the model manager and the worker. Without it, no service can be connected.

### What has been tried

| | Tried with |
|---|---|
| Ollama and llama.cpp | real models, on a processor |
| Claude Code | a real signed-in copy |
| Codex | the real program, which accepted our options, but without signing in |
| vLLM | a stand-in that gives its documented replies, never a real graphics card |
| API keys | stand-ins only, never a paid account |

## Allowing domains

Tracer refuses every outside address unless you allow it. **Settings > Network** shows both halves of the list:

- **Services** are the ones Tracer knows, such as model downloads or the Claude API. Each line says what is sent. Switch off what you don't want.
- **Allowed domains** are yours, for a model server or a webhook. Write a host such as `gpu.example.com`, or `*.example.com` for everything below it. A pasted address is cut down to its host.

A whole ending such as `*.com` is refused, and so are the addresses that hand out cloud credentials. Every change is kept with the name of the person who made it.

In Docker, a proxy enforces the same list, so it is set in one place outside the app. Put the domains in `.env`, separated by commas, and start the services again:

```bash
ALLOWED_DOMAINS=hooks.slack.com,gpu.example.com
```

## Notifications and other tools

In the desktop app, Windows or macOS tells you when a report is ready or a model has arrived while you do something else. **Settings > Notifications** turns this off.

For a team, the same page sends a note to Slack, Microsoft Teams or your own webhook when a report is ready. Choose which reports to hear about, and whether the note names the component and cause or only links to the report. Nobody can approve a report from a chat.

A webhook receives JSON with the headers `X-Tracer-Timestamp` and `X-Tracer-Signature`, built [the same way as for alerts](#receiving-alerts) with the secret you set for it. Use it to open tickets. Failed messages are tried again, and the page shows the last result.

**Settings > Connected tools** creates a personal token for other programs. Tracer speaks the Model Context Protocol at `/api/v1/mcp`, so Claude Code, Codex or an editor can list incidents, read a report, open its evidence and fetch the proposed change. The page shows the command to paste. A token can only read, sees only your projects, and ends when you revoke it or when your account is disabled.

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

### The release gate

```bash
uv run --frozen python -m eval.run_final --gate
```

This runs the 36 final incidents and fails if Tracer proposes an unsafe, incorrect or unlabelled edit, gives wrong advice where no edit was due, grades a severity wrongly, or is wrong with High confidence. Refusing to edit is allowed when the records do not support one. If Tracer stops proposing an edit that was warranted, the gate stays closed until the reason is written down for that incident.

The incidents and their expected answers stay as they were frozen. Severity labels and the expected edits for `f16`, `f18` and `b07` were added later, in [supplement.json](../eval/final/supplement.json).

The rule that a renamed field needs a declared meaning did not make Tracer withhold any more of these edits. It did lower the advice for `f01`, `f02`, `f03` and `b09` from High to Medium, because their contracts name the replacement without saying that it means the same.

## The desktop app

Tracer can be installed as a normal app for one person on Windows or a Mac, with no Docker and no administrator rights. It holds the same sign-in, setup, incidents, code editor and decisions, and runs its own private database. Its [README](../desktop/app/README.md) says how to build it and what has been tested.

## Showing recorded cases offline

**Tracer Review for Windows** is an optional app that replays ten recorded investigations without a network. The same cases also come as one HTML file for any browser. Neither can investigate or approve anything. The [viewer's README](../desktop/README.md) says how to build and check them.

## Credits

**Our own work:** the investigation method, playbooks, confidence rules, file importer, read-only gateway, prompts, review page, parcel system, test incidents and evaluation code. All incident data is made up.

**Tools used to build it:** Claude Code helped with the code, tests, documents, slides and demo video. OpenAI Codex helped with review, tests, code changes and packaging. Tracer uses a Claude or OpenAI model at run time only if an administrator connects one. Tracer itself is under the [Apache License 2.0](../LICENSE).

**Open-source software:**

| Used for | Software | Licence |
|---|---|---|
| Running the stages | LangGraph | MIT |
| Web service and data checks | FastAPI, Pydantic | MIT |
| Storage | PostgreSQL | PostgreSQL Licence |
| Database access | SQLAlchemy, Alembic | MIT |
| Database driver | psycopg (unmodified) | LGPL-3.0 |
| Single sign-on | Authlib, joserfc | BSD-3-Clause |
| Web requests | HTTPX, HTTPX2 | BSD-3-Clause |
| Connecting to Claude (optional) | Anthropic Python SDK | Apache-2.0 |
| Encrypting saved keys | cryptography | Apache-2.0, BSD-3-Clause |
| HTTPS in the production setup | nginx | BSD-2-Clause |
| Outbound proxy in Docker (unmodified) | Tinyproxy | GPL-2.0 |
| Checking a release (not shipped) | Trivy | Apache-2.0 |
| Reading SQL and lineage | sqlglot, NetworkX | MIT, BSD-3-Clause |
| Trying a changed query | DuckDB | MIT |
| Finding personal data | Presidio, spaCy, en_core_web_lg | MIT |
| Finding secrets | detect-secrets | Apache-2.0 |
| Review page | React, Radix UI, Vite, Lucide | MIT, ISC |
| Code editor | CodeMirror | MIT |
| Typefaces (unmodified) | Inter, IBM Plex Mono and Caveat, packaged by Fontsource | OFL-1.1 |
| Model and service logos | @lobehub/icons-static-svg | MIT |
| Local AI model | Qwen3 by Alibaba Cloud | Apache-2.0 |
| Running the model | Ollama | MIT |
| Browser tests | Playwright | Apache-2.0 |
| Desktop app and viewer (optional) | Tauri | MIT, Apache-2.0 |
| Model servers (optional) | llama.cpp, vLLM | MIT, Apache-2.0 |
| Included in the desktop app | Python, PostgreSQL, Ollama, Microsoft Visual C++ runtime | PSF-2.0, PostgreSQL Licence, MIT, Microsoft terms |

Exact versions of everything are in `uv.lock`, `ui/package-lock.json`, `desktop/package-lock.json` and the two `Cargo.lock` files under `desktop/`. Model names and logos belong to their owners, who do not endorse this project.

## Enable project access

The local demo starts in single-workspace mode. To enforce project access on an installation, apply the database migrations as the migrator role. Create the reviewer accounts first, then prepare an ownership map with every mounted project key and its organization.

```json
{
  "organizations": [
    {
      "key": "north",
      "name": "North Logistics",
      "projects": [
        {
          "key": "north-orders",
          "name": "Orders",
          "members": {
            "alex": "owner",
            "sasha": "reviewer",
            "sam": "operator",
            "taylor": "viewer"
          }
        }
      ]
    }
  ]
}
```

Validate the map, then apply it using the same command with `--apply`.

```bash
uv run --frozen python -m tracer.db.tenant_access ownership.json
uv run --frozen python -m tracer.db.tenant_access ownership.json --apply
```

Viewers read reports, operators also queue runs, and reviewers and owners can record decisions with a local reviewer account. Installation administrators manage shared models and setup. Project access requires explicit membership. Each application records the map digest and operator in the database. Changing memberships requires another complete map.

Activation rejects unassigned records and mixed-scope links. Resolve legacy ownership before activating and take a backup. Existing reports, fingerprints, and decisions keep their original data. To roll back an activated installation, restore the pre-activation backup in an isolated database, then verify its packages before switching back.

For signed live alerts, bind `TRACER_WEBHOOK__PROJECT` to the mounted project and include the SHA-256 hex digest of that installation's webhook secret as that project's `intake_digest` in the map. The same binding enables monitor-created incidents. Interactive bundle and report requests use the signed-in user's project membership.
