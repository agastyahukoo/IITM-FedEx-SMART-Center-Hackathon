# Usage

## 1. Overview

Level 1 diagnoses incidents. Level 2 adds a proposed response and a human review step.

## 2. System requirements

Allow 8 GB of container memory, 15 GB of disk space and a free local port 8080.

## 3. Software dependencies

The native launcher uses uv, Node.js 22 with npm and PostgreSQL 16 or 17. The container launcher uses Docker with Compose v2. The model-enabled Docker command also requires GNU Make and a POSIX shell.

## 4. Installation

Without Docker, run `uv run --frozen --python 3.12 start.py` as a regular user. It installs the locked dependencies, builds the interface and starts a temporary PostgreSQL cluster on a free loopback port. No existing database or account is required. Set `PG_BIN` to the PostgreSQL bin folder if auto-detection fails. Keep ports 8080 and 8081 available. Use `quit` to stop and remove the temporary database. Export reports before closing.

For Level 1, append `--milestone 1`. For a model-assisted lab, run Ollama locally, pull `qwen3:8b-q4_K_M` and append `--model`. For one evidence folder, append `--bundle PATH` instead, followed optionally by `--milestone 1` or `--model local`. The folder command skips the UI build.

With Docker, start Docker. From the repository root run `.\Demo-Tracer.cmd` on Windows or `bash verify-tracer.sh --demo` on macOS/Linux. The first build needs internet access.

## 5. Environment configuration

The lab generates temporary credentials. The separate Compose stack uses [.env.example](../.env.example) defaults. Keep it on localhost. Set `TRACER_MILESTONE=1` in `.env` for diagnosis only. The default is Level 2.

## 6. API and model configuration

For the model-enabled stack, run `make up CPU=1` instead of the lab. This downloads Qwen3 4B through Ollama. Use the local reviewer login configured by `DEMO_REVIEWER` in `compose.yaml` or your `.env`. Choose **Run bundle** and select `golden_documented`. Stop with `make down CPU=1`.

## 7. Incident input format

See [bundle format](BUNDLE_FORMAT.md) and the [minimal example](examples/minimal). Compose mounts `eval/cases` read-only by default.

## 8. Execution

Open http://127.0.0.1:8080. For the lab, sign in with the credentials printed in the terminal. Enter `list` to view faults or `quit` to stop.

## 9. Expected output

Each investigation produces an [approval package](example/package.json), [HTML report](example/report.html), [trace](example/trace.ndjson) and [usage record](example/usage.json).

## 10. Sample incident

At the lab prompt, enter `break rename_field booking-api`. The booking service renames a weight field while the parcel query still reads the old name. Open the incident to review the evidence.

## 11. Known limitations

The lab uses synthetic data and defaults to rules only. The standard adapters read exported records. Direct cloud integrations are outside this build.

## Tests

Use only a disposable database for `tests/test_tracer_hidden_cases.py`. The fixture drops and recreates the database selected by `TRACER_TEST_DB`. Check `TRACER_TEST_ADMIN_URL` first.

## Reviewer controls

1. Sign in. The inbox lists incidents, most severe and unreviewed first.
2. Open an incident. While it is investigating, the progress panel shows each question, the tool that is used and the source that is read.
3. When the package is ready, the first screen answers four questions: what broke, why, what should change (a small diff labelled "PROPOSED, NOT APPLIED", or why no change is proposed yet) and how sure the agent is. Severity, verdict and coverage gaps are above it. The tabs hold:
   - **Findings**: the chain of claims from symptom to cause. Each is marked established or inferred and links to its evidence.
   - **Proposal**: the proposed response, scope, evidence, risks, checks and rollback.
   - **Impact**: how severe it is and why, what is affected or at risk, how the failure travelled, and what lies upstream and downstream.
   - **Steps**: the whole run in order, with the reason for each read. It can be narrowed to one kind of step.
   - **Hypotheses**: which explanations were considered, and why each was closed or left open.
   - **Evidence**: every record that the conclusions rest on. Click one to see its sanitised excerpt.
   - **Timeline**: what happened when.
   - **Run**: usage, coverage and investigation loops. JSON and the HTML report are available above the summary.
4. Use the bar under the summary. Choose **Approve recommendation** or **Approve assessment**, **Reject** (reason required) or **Request more investigation** (question required, queues a linked follow-up run). Approval only records your decision; nothing is applied anywhere.

If another revision appears while you are deciding, the decision is refused with a message and you reload.

## Ways to start an investigation

| First signal | How |
|---|---|
| The platform fails and nobody says so | the scheduled check notices it when `MONITOR_INTERVAL_S` is above 0 (below) |
| A person sees something odd | **Report a problem** in the inbox, in plain words |
| A monitoring tool sends an alert | the signed alert endpoint (below) |
| A folder of evidence, with or without an alert or a ticket | **Run bundle**, or `make local BUNDLE=/path/to/folder` |

A report or a ticket only says where to look. It is untrusted text and never counts as evidence for a cause.

## The scheduled check

With `MONITOR_INTERVAL_S=30` in `.env`, the gateway looks at the records of every project source twice a minute. It opens an incident for failed runs, late deliveries, runs that never started and measurements far outside their usual range. Signals that depend on each other become one incident, and the same problem is not opened twice. The inbox shows what is watched and when it was last checked. The check only reads.

The parcel lab supports fault injection through the `lab>` prompt.

## Reading the grades

- **High**: the mechanism is established, every link is established, at least two independent sources agree, and the strongest rival explanation was rejected with evidence or has no record supporting it.
- **Medium**: the mechanism is supported but a link is inferred, or a rival is still open.
- **Low**: only symptoms are established. The package lists the missing evidence.

One message about something outside the failing component (a dependency was down, a worker was lost) is Low until a second source confirms it.

The model may only lower a grade, and only for a stated doubt that the records it cites support. It never raises one. It may add risks and checks to the advice; the action itself stays as the rules wrote it, unless a rewording keeps every term and limit.

## Running your own bundle

`make local BUNDLE=/path/to/folder` investigates one folder and prints what broke, why, what should change and how sure the agent is. It writes `report.html`, `package.json`, `trace.ndjson` and `usage.json` under `runs/local/<name>/`. Add `WITH_MODEL=1` to use the verified local model, `MILESTONE=1` for diagnosis only, or `RESOURCE=<name>` when the folder holds no alert. With a running stack:

Put a folder in the mounted bundles directory with the files described in `config/source_mappings/tracer-bundle_1.toml` and a `manifest.json`, then press **Run bundle**.

## Settings

Settings come from `config/tracer.toml` and `TRACER_` environment variables (`__` separates nested names). Useful ones:

| Setting | Meaning |
| --- | --- |
| `TRACER_MILESTONE` | `1` writes only the phase note instead of advice |
| `TRACER_MODEL__ENABLED` | `false` runs rules-only: roles read `disabled`, packages are not degraded |
| `TRACER_MODEL__DIGEST` | The model digest the worker must match |
| `TRACER_BUDGET__WALL_CLOCK_S` | Time limit per run |

## Exports

For a published revision the API serves `report.html` (self-contained, evidence anchors), `report.md`, the JSON package, `trace` (JSON lines) and `usage`.

## Exporting runs from a running stack

With the server running and local Python dependencies installed, use the appropriate reviewer credentials for this deployment. The examples use the isolated demo account.

```bash
uv run python -m eval.run_bundle --user reviewer --password change-me-now --bundle golden_documented --output runs
uv run python -m eval.run_bundle --user reviewer --password change-me-now --all --output runs
uv run python -m eval.run_eval --repeats 3 --output runs
```

Each run gets its own directory containing package.json, report.html, trace.ndjson and usage.json. The first two commands work without answer keys. The evaluator works only on known practice cases, checks every repeat against the supplied fields and compares selected outcomes across repeats. It fails on missing expected cases. The commands start fresh runs. The exports capture the state at export time. Download the current revision from the incident page for a subsequent review decision.

## Signed alert intake

For a registered snapshot, obtain its bundle_handle from the authenticated GET /api/v1/bundles response. Send the primary alert as JSON to POST /api/v1/alerts with that handle, project and environment. Include the original source_event_id, rule, fired_at and full resource object. Set X-Tracer-Timestamp to current UTC ISO 8601 and X-Tracer-Signature to the lowercase HMAC-SHA256 hex digest over the timestamp, a literal dot and the exact request body bytes, using WEBHOOK_SECRET. Keep signing in the trusted collector. The default window is five minutes. A mismatched handle or identity returns 422.

## Live collection

An alert sent without a bundle_handle starts a read-only collection when its project has a source. The gateway reads `live.sources` (project to folder) or `live.root/<project>`; Compose mounts `${SOURCES_DIR:-./runs/sources}` read-only at `/sources`. A source is an export folder in any format that `make import` reads. The gateway copies its regular files (no hidden files or symbolic links, at most `live.max_files` files and `live.max_bytes` bytes) into a read-only snapshot named after the run. The received alert seeds the conversion: it is the primary alert and sets the evidence cutoff, so a source that holds only a catalogue and metric samples is enough, and native alerts for the same event are not duplicated. Each file's SHA-256 is recorded in `collection.json`. The package's `identity.input_source` says `live_collection` with the file count and digest, or `recorded_bundle`. A project without a source, or a source that cannot be read, gives an inconclusive package with input mode `none` and the reason as a coverage gap. `eval.run_live` writes `result.json` with `outcome` `package` or, if no package could be produced, `harness_error`.

```bash
make live-sources
WEBHOOK_SECRET=... make alert ALERT=eval/live_example/alert.json
```

`make live-demo` runs the same collection and investigation in process, without the stack, and prints the verdict and the report path.

## Browser workflow check

Use a disposable local test database with only one pending run, created from the supplied `golden_documented` fixture at milestone 2. This test records real decisions in that database. Keep other reviewers out of it. Start the services at 127.0.0.1:8080, queue golden once, and wait for its review package. Install Playwright for Python in a test environment and install its Chromium browser. Set TRACER_TEST_USER and TRACER_TEST_PASSWORD to the isolated reviewer credentials. From this directory run `python tools/review_browser.py`. Optionally set CHROMIUM_PATH and TRACER_SHOTS. The check verifies exports, approval, rejection, a new investigation, revision history and mobile width. Use a fresh database for each run.
