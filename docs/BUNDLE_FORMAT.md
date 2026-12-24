# Bundle format

Tracer investigates a snapshot of evidence called a bundle: a folder with a `manifest.json` and one file per source. The bundle adapter reads only the files and fields listed in `config/source_mappings/tracer-bundle_1.toml`; any other field is dropped and reported as a coverage note in the package. Every file except `manifest.json` and `alerts.json` is optional. A missing file is reported as a coverage gap, never guessed.

## Running your own incident

| Command | What it does |
|---|---|
| `make local BUNDLE=/any/path` | Imports the folder if needed and investigates it in process against the local Postgres. Writes `runs/local/<name>/package.json` and `report.html`. No Docker needed. |
| `make run BUNDLE=/any/path` | Imports the folder into `runs/imports/`, waits for the running stack to register it (the gateway rescans every 10 seconds), queues a run and prints the outcome. |
| `make import BUNDLE=/any/path OUT=/target` | Only converts the folder into a bundle, printing the import notes. |

Pass `RESOURCE=<name>` when the folder holds no alert and no failure, to name the affected resource. A folder that already has a `tracer-bundle/1` manifest is copied unchanged.

## Formats the importer recognises

Files are recognised by their content, not their name, anywhere under the folder (hidden folders are ignored). Files whose names promise the answer (`answer`, `solution`, `ground truth`, `expected.json`, `expected_cause.txt`, `key.json`), archives, symbolic links, files over 8 MiB and files that are not UTF-8 are skipped with a note.

| Input | Recognised by | Becomes |
|---|---|---|
| Cloud Logging JSON (array, or JSONL from `gcloud logging read --format=json`) | `logName`, or `insertId` and `timestamp` | service log entries: service from the resource labels, HTTP status, severity, message, latency |
| BigQuery `INFORMATION_SCHEMA.JOBS` rows (CSV, JSON or JSONL) | `job_id` with `creation_time`, `state` or `error_result` | warehouse jobs, lineage from referenced and destination tables, and a run per job whose task is not in an orchestrator export (task from the `airflow-task`, `task_id` or `task` label, else `bq:<destination>`) |
| Composer or Airflow task-instance export (CSV, JSON or JSONL) | `dag_id` and `task_id` | task runs (state, try number, logical or execution date as the batch), control edges from `upstream_task_ids`, data edges from `inlets` and `outlets`; a job created during a run is linked to it |
| `git log` text (default, `--pretty=fuller`, with `--name-status` or `--stat`) | lines starting `commit <sha>` | change events of kind `commit` with files and subject; author names and emails are not kept, and commit time is not treated as a deployment time |
| Plain-text logs | lines starting with an ISO-8601 timestamp, optionally followed by a level | service log entries named after the file; following lines without a timestamp (stack traces) join the entry; HTTP status taken from `status=`, `code=` or access-log form |
| Any other CSV, TSV, JSON, JSON Lines, YAML or Markdown table | what its columns mean (`tracer/ingest/generic.py` lists the synonyms: for example `started_at`, `start_time` or `begin` for a start) | runs, changes, schemas, metrics, lineage, quotas, provider events, access changes, alerts, assets or past incidents, whichever the columns describe |
| Before and after copies of a configuration file (`config_before.yaml` and `config_after.yaml`, `old/x.json` and `new/x.json`) | the shared name | one setting change per differing key, with both values |
| `.sql`, `.py`, `.java` or `.scala` file | extension, and the failing work or error naming it | the failing revision of the code, so the line that failed can be read |
| `README*` | file name | operator notes appended to the alert message; the text is untrusted and goes through the same sanitiser |
| Native bundle files at the top level (table below) | file name | copied, and merged with converted records of the same file |

When no alert is present, the alert is the latest failed run, else the service with the most error entries, else the resource named with `RESOURCE`. The data cut-off is the latest observation time read, compared as instants (so `-08:00` and `Z` times order correctly), including the event and observation times of native files as the mapping defines them; the environment comes from the alerts when they agree. Timestamps without an offset are read as UTC and noted. Fields the importer does not use and files it does not recognise are listed in `import_notes` in the manifest, and appear in the package under coverage notes.

## Adding a source of evidence

1. **A new file or export.** Put it in the folder. If its columns mean something Tracer knows (a start, a status, a version, an owner), it is read as it is. If a name is not recognised, add it to the synonyms in `tracer/ingest/generic.py`.
2. **A fixed format of your own.** Copy `config/source_mappings/tracer-bundle_1.toml`, name your files and fields in the copy, and give the manifest the matching `schema`. No code changes. Fields that are not named are never read.
3. **A system that is queried live.** Add an adapter beside `tracer/gateway/adapters/bundle.py` that answers the same read-only capabilities. The gateway stays the only part that can read, so masking, limits and the trace apply to the new source as well.

Structured records (runs, jobs, schemas, metrics) and unstructured ones (logs, stack traces, tickets, notes) can be mixed in one folder.

## Manifest

| Field | Meaning |
|---|---|
| `schema` | must be `tracer-bundle/1` |
| `scenario_id` | free identifier for the snapshot |
| `environment`, `project` | scope recorded on the incident |
| `data_cutoff` | evidence later than this is not read |
| `primary_alert` | `alert_id` of the alert to investigate |
| `import_notes` | optional list of strings, shown as coverage notes |

## Source files

| File | Top-level key | Evidence type | Matched on | Time field | Fields read |
|---|---|---|---|---|---|
| `alerts.json` | `alerts` | alert | all | fired_at | alert_id, source_event_id, fired_at, rule, threshold, reporting_interval, resource, environment, message, origin_ref, metric, comparator, percentile, status_class, window, batch, partition, logical_date |
| `policy.json` | `policies` | delivery_policy | asset | — | policy_id, asset, kind, cadence_minutes, grace_minutes, timezone, anchor, business_rule |
| `policy.json` | `maintenance` | maintenance_window | asset | start | asset, start, end |
| `catalog.json` | `assets` | asset_catalog | name | — | name, type, criticality, owner, policy_id |
| `freshness.json` | `samples` | freshness_sample | asset | sampled_at | asset, sampled_at, latest_published_batch, latest_published_at, state |
| `metrics.json` | `samples` | metric_sample | asset | sampled_at | asset, metric, column, value, sampled_at, batch, unit |
| `pipeline_runs.json` | `runs` | task_run | task, pipeline | started_at | run_id, pipeline, batch, task, status, attempt, started_at, ended_at, warehouse_job_id, upstream_failed, environment, region, partition_type, backfill, code_revision, error, identity, service_account, record_id, record_revision, supersedes, authoritative |
| `batch_manifests.json` | `manifests` | batch_manifest | asset | sealed_at | manifest_id, asset, batch, sealed_at, partitions_expected, partitions_arrived, count_check, producer_revision, run_id, duplicate_keys |
| `warehouse_jobs.json` | `jobs` | warehouse_job | job_id | created_at | job_id, task, state, created_at, ended_at, error, query_file, referenced_tables, destination_table, identity, service_account |
| `schema_snapshots.json` | `snapshots` | schema_snapshot | table | captured_at | table, captured_at, version, columns |
| `deployments.json` | `deployments` | deployment_event | target | deployed_at | deploy_id, target, environment, kind, repo, revision, previous_revision, deployed_at, files, summary, setting, previous_value, new_value, identity, permission, resource, scope, change |
| `contracts.json` | `contracts` | data_contract | asset | effective | contract_id, asset, version, effective, fields, migration_note |
| `lineage.json` | `edges` | lineage_edge | from, to | observed_at | from, to, kind, verified, observed_at |
| `consumers.json` | `consumers` | consumer_schedule | asset | — | asset, type, schedule, next_due, last_run_status, last_run_at |
| `api_attempts.jsonl` | one object per line | service_log | service | ts | ts, service, batch, status, severity, attempt, message, request_id, trace_id, retry_of, latency_ms |
| `service_health.json` | `events` | provider_incident | service | started_at | event_id, service, region, started_at, ended_at, summary |
| `quota.json` | `quotas` | quota_usage | service | sampled_at | service, metric, limit, usage, sampled_at |
| `history.json` | `incidents` | past_incident | all | closed_at | incident_id, closed_at, summary, failure_class, operation |

Two run records can describe the same attempt (the same run, task, batch and attempt number, begun at the same time). When they disagree on how it ended, the order of the file decides nothing: the record that another names in `supersedes`, a lower `record_revision`, or one without `authoritative` where the other has it, gives way. Without such a mark both are cited, the attempt counts as neither failed nor succeeded, and the package asks for the scheduler's own final state.

A service call counts for the failing batch when its `batch` says so. `batch` can be a full time or a clock time such as `09:00`; a clock time is read in UTC, in the policy's time zone, in the offset the batches are written in and in the offset of the call itself, and is used only when exactly one batch on record fits. A call without a usable batch is matched by its time, and the package says so. Only a shared `request_id` or `trace_id`, or a `retry_of` that names the earlier request, shows that a call was repeated; a success of another request is reported but proves no recovery. Calls after the failure are never used to explain it.

A deployment is named as the trigger of a changed input only when the records link it: a verified lineage edge from its `target` to the input, the same `environment`, a time between the last good and the failing batch, and a tie to what arrived, which is the `producer_revision` in `batch_manifests.json` or the changed field in the deployment's own record. A deployment that merely fits in time is listed as a question. One that a record contradicts is set aside, with the reason.

A field that was renamed at its source is treated as the same field only when `contracts.json` documents both names and they agree on all four properties: `type`, `unit`, `scale` and `nullable`. In `fields`, give the new field those properties, name the earlier field in `replaces`, and describe the earlier field too: either keep the earlier version of the contract in the file, or put the earlier properties under `previous`. Write `"unit": "none"` for a field without one; a property left out counts as unknown, and no rename is proposed. A `migration_note` can stop a proposal by saying that something changed. It can never authorise one.

Repository files are read from `repo/<repo>/<revision>/<path>` when a warehouse job names a `query_file` with a known revision.

The alert decides what observation tests. Structured fields win over the message: `metric` (for example `error_rate`, `latency`, `quota`, `health`, `row_count`, `null_rate`), `comparator` (`above`, `at_least`, `below` or `at_most`; symbols such as `>=` and wording such as "fewer than" are read too, and any other value leaves the alert inconclusive), a numeric `threshold` (a number or a numeric string), `unit`, `column`, `percentile`, `status_class` (`non_2xx`, `5xx`, `4xx` or codes such as `503,504`), `window` (minutes or an ISO 8601 duration) and the batch as `batch`, `partition` or `logical_date`. Otherwise the message is read, for example "p95 latency above 10 s over the last 15 minutes" or "failed for the 10:00 UTC batch". Anything not stated falls back to `[observe]` in `config/tracer.toml` and is marked as a default in the alert-rule calculation. When the structured rule and the message disagree, the structured rule is used and the disagreement is listed as a coverage gap.

A row-count or null-rate alert with a comparison and a threshold is decided by that rule alone, on the observation of the named measure for the named batch recorded before the evidence cutoff. Equality breaches `at_least` and `at_most` but not `above` or `below`. A missing measure, a missing batch, an observation only after the cutoff, a stale latest observation (more than two sampling intervals old when no batch is named), a different unit or an unsupported comparison leaves the alert inconclusive and names what is missing; recent history is recorded as context and never decides such an alert. Without a stated rule, a table alert is still scored against its own history.

What each signal needs: a freshness alert needs `policy.json`, `freshness.json` and `catalog.json`; a task or pipeline alert needs `pipeline_runs.json`; a row-count or null-rate alert on a table needs at least five `metrics.json` samples for the same metric; a service alert needs `api_attempts.jsonl`, `quota.json` or `service_health.json`. Lineage edges let the walk reach the first failing component; without them the alerting resource is the only one checked.

## Complete minimal example

This bundle is in `docs/examples/minimal` and is run by the test suite. A task fails reading its input table twenty minutes after a role was removed from its service account; Tracer names the task, supports a revoked entitlement and proposes a recommendation for review.

`manifest.json`

```json
{
 "schema": "tracer-bundle/1",
 "scenario_id": "minimal",
 "environment": "production",
 "project": "example-project",
 "data_cutoff": "2026-12-18T06:30:00Z",
 "primary_alert": "al-1"
}
```

`alerts.json`

```json
{
 "alerts": [
  {
   "alert_id": "al-1",
   "fired_at": "2026-12-18T06:20:00Z",
   "rule": "task_failed",
   "resource": {"name": "load_invoices", "type": "task"},
   "environment": "production",
   "message": "load_invoices failed for the 06:00 batch"
  }
 ]
}
```

`catalog.json`

```json
{
 "assets": [
  {"name": "load_invoices", "type": "task", "criticality": "high", "owner": "team-billing"},
  {"name": "raw_invoices", "type": "table", "criticality": "medium", "owner": "team-billing"},
  {"name": "invoices", "type": "table", "criticality": "high", "owner": "team-billing"}
 ]
}
```

`lineage.json`

```json
{
 "edges": [
  {"from": "raw_invoices", "to": "load_invoices", "kind": "data", "verified": true, "observed_at": "2026-12-18T05:00:00Z"},
  {"from": "load_invoices", "to": "invoices", "kind": "data", "verified": true, "observed_at": "2026-12-18T05:00:00Z"}
 ]
}
```

`pipeline_runs.json`

```json
{
 "runs": [
  {"run_id": "r-0500", "pipeline": "billing", "batch": "2026-12-18T05:00:00Z", "task": "load_invoices", "status": "success", "attempt": 1, "started_at": "2026-12-18T05:00:10Z", "ended_at": "2026-12-18T05:02:00Z", "warehouse_job_id": "job-0500", "environment": "production", "backfill": false},
  {"run_id": "r-0600", "pipeline": "billing", "batch": "2026-12-18T06:00:00Z", "task": "load_invoices", "status": "failed", "attempt": 1, "started_at": "2026-12-18T06:00:10Z", "ended_at": "2026-12-18T06:01:30Z", "warehouse_job_id": "job-0600", "environment": "production", "backfill": false, "error": "Access Denied: Table example-project:billing.raw_invoices: User does not have permission bigquery.tables.getData"}
 ]
}
```

`warehouse_jobs.json`

```json
{
 "jobs": [
  {"job_id": "job-0500", "task": "load_invoices", "state": "DONE", "created_at": "2026-12-18T05:00:12Z", "ended_at": "2026-12-18T05:01:58Z", "referenced_tables": ["raw_invoices"]},
  {"job_id": "job-0600", "task": "load_invoices", "state": "FAILED", "created_at": "2026-12-18T06:00:12Z", "ended_at": "2026-12-18T06:01:28Z", "error": {"reason": "accessDenied", "message": "Access Denied: Table example-project:billing.raw_invoices: User does not have permission bigquery.tables.getData"}, "referenced_tables": ["raw_invoices"]}
 ]
}
```

`deployments.json`

```json
{
 "deployments": [
  {"deploy_id": "d-1", "target": "billing", "kind": "identity", "deployed_at": "2026-12-18T05:40:00Z", "identity": "billing-loader", "permission": "roles/bigquery.dataViewer", "resource": "raw_invoices", "change": "removed", "summary": "service account role cleanup"}
 ]
}
```

Run it with `make local BUNDLE=docs/examples/minimal`.
