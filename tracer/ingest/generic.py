import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tracer.common.readings import outcome, timestamp
from tracer.ingest.exports import file_changes, record_changes
from tracer.ingest.formats import NAME_STAMP, Collected, decoded, log_entries
from tracer.ingest.reshape import (
    conversation,
    flattened,
    linked,
    patches,
    plain,
    rows_as_told,
    series,
    status_page,
    subject_from,
)
from tracer.ingest.told import ticket

Row = dict[str, Any]

MEANINGS: dict[str, tuple[str, ...]] = {
    "start": ("started_at", "start_time", "start_date", "start", "begin", "began_at", "execution_start"),
    "end": ("ended_at", "end_time", "end_date", "end", "finished_at", "completed_at", "finish_time"),
    "when": (
        "fired_at",
        "triggered_at",
        "raised_at",
        "opened_at",
        "detected_at",
        "reported_at",
        "timestamp",
        "time",
        "when",
        "ts",
        "occurred_at",
        "event_time",
        "datetime",
        "at",
        "date",
        "created_at",
        "recorded_at",
    ),
    "changed": (
        "deployed_at",
        "changed_at",
        "applied_at",
        "released_at",
        "merged_at",
        "committed_at",
        "effective_at",
        "modified_at",
        "updated_at",
    ),
    "sampled": ("sampled_at", "captured_at", "observed_at", "measured_at", "snapshot_at", "snapshot_time"),
    "closed": ("closed_at", "resolved_at", "occurred_on"),
    "batch": (
        "batch",
        "logical_date",
        "execution_date",
        "partition",
        "partition_date",
        "run_date",
        "batch_date",
        "business_date",
        "data_date",
        "data_interval_start",
        "ds",
    ),
    "task": ("task", "task_id", "task_name", "job", "job_name", "step", "step_name", "node", "model"),
    "pipeline": ("pipeline", "pipeline_name", "pipeline_id", "dag", "dag_id", "workflow", "workflow_name"),
    "status": ("status", "state", "result", "outcome", "conclusion", "phase"),
    "run": ("run_id", "execution_id", "run", "build_id"),
    "attempt": ("attempt", "try_number", "attempt_number", "retry"),
    "error": ("error", "error_message", "exception", "failure_reason", "stack_trace", "traceback", "reason"),
    "job": ("warehouse_job_id", "query_id", "bq_job_id", "job_id"),
    "revision": (
        "revision",
        "commit",
        "commit_sha",
        "sha",
        "git_sha",
        "code_revision",
        "version",
        "new_version",
        "to_version",
        "image_tag",
    ),
    "previous": (
        "previous_revision",
        "previous_version",
        "old_version",
        "from_version",
        "parent",
        "previous_commit",
    ),
    "target": (
        "target",
        "service",
        "component",
        "object",
        "workload",
        "entity",
        "scope",
        "application",
        "app",
        "system",
        "resource",
        "repo",
        "repository",
        "package",
        "library",
    ),
    "setting": ("setting", "parameter", "config_key", "key", "property", "variable", "option"),
    "old": ("previous_value", "old_value", "before", "old", "from_value"),
    "new": ("new_value", "after", "new", "to_value", "current_value"),
    "files": ("files", "changed_files", "paths", "file", "files_changed"),
    "text": ("summary", "message", "description", "title", "change", "subject", "text", "details", "notes"),
    "kind": ("kind", "change_type", "type", "category"),
    "identity": ("identity", "principal", "member", "service_account", "user", "grantee"),
    "permission": ("permission", "role", "privilege", "binding"),
    "action": ("change", "action", "operation", "method"),
    "table": ("table", "table_name", "table_id", "dataset_table", "relation", "asset", "entity", "name"),
    "column": ("column", "column_name", "field", "field_name"),
    "type": ("data_type", "type", "column_type", "field_type"),
    "nullable": ("nullable", "is_nullable", "mode"),
    "columns": ("columns", "fields", "schema"),
    "asset": ("asset", "table", "table_name", "dataset", "name", "entity"),
    "metric": ("metric", "metric_name", "measure", "check_name"),
    "value": ("value", "metric_value", "observed", "observed_value", "actual"),
    "upstream": ("from", "upstream", "source", "source_table", "parent", "src", "input"),
    "downstream": ("to", "downstream", "target", "target_table", "child", "dst", "destination", "output"),
    "criticality": ("criticality", "tier", "priority", "importance", "business_criticality"),
    "owner": ("owner", "team", "owning_team", "owner_team"),
    "severity": ("severity", "level", "log_level", "loglevel"),
    "request": ("request_id", "req_id", "x_request_id", "correlation_id"),
    "trace": ("trace_id", "trace"),
    "retried": ("retry_of", "retried_request_id", "original_request_id"),
    "rule": ("rule", "alert", "alert_name", "alertname", "alert_rule", "policy_name", "condition"),
    "affected": (
        "affected_resource",
        "affected_component",
        "affected_asset",
        "affected_table",
        "affected_service",
        "affected_pipeline",
        "affected_job",
        "impacted_resource",
    ),
    "alert": ("alert_id", "alarm_id", "notification_id"),
    "incident": ("incident_id", "ticket", "ticket_id", "postmortem_id", "issue_id", "id"),
    "cause": ("root_cause", "cause", "resolution", "fix", "lessons", "remediation"),
    "limit": ("limit", "quota", "quota_limit", "max", "allowed"),
    "usage": ("usage", "used", "current_usage", "consumed", "usage_value"),
    "service": (
        "service",
        "service_name",
        "api",
        "component",
        "source",
        "logger",
        "container",
        "app",
        "client",
    ),
    "region": ("region", "location", "zone"),
    "expected_parts": ("partitions_expected", "expected_partitions", "files_expected", "expected_files"),
    "arrived_parts": ("partitions_arrived", "arrived_partitions", "files_arrived", "received_files"),
    "code": ("status_code", "http_status", "response_code", "code"),
}


WORDS = {
    "start": r"start(?:ed|s)?|began|begin|begun|created|launched|submitted|opened|onset",
    "end": r"end(?:ed|s)?|finish(?:ed)?|complet(?:ed|ion)|stop(?:ped)?",
    "changed": r"deploy(?:ed|ment)?|release[d]?|merged|applied|changed|modified|updated|committed|pushed|rolled|effective",
    "sampled": r"sampled|captured|measured|observed|snapshot|collected|scanned|taken|profiled|computed",
    "closed": r"closed|resolved",
    "when": r"time|timestamp|ts|at|on|utc|date|datetime",
    "error": r"error|errors|exception|failure|traceback|stderr|stacktrace|excerpt|tail",
    "text": r"message|msg|note|comment|body|headline|description|desc|details?|explanation",
    "status": r"status|state|outcome|conclusion",
    "task": r"task|job|step|query|notebook|activity",
    "pipeline": r"pipeline|dag|workflow|flow",
    "table": r"table|view|relation",
    "asset": r"table|view|dataset",
    "column": r"column|field",
    "revision": r"commit|sha|revision|version",
    "usage": r"used|usage|consumed|consumption",
    "limit": r"limit|quota|ceiling",
    "region": r"regions?|locations?|zones?",
}
TIMES = {"start", "end", "changed", "sampled", "closed", "when"}
CLAIMED = {name for names in MEANINGS.values() for name in names}

WRAPPERS = (
    "labels",
    "annotations",
    "metadata",
    "attributes",
    "properties",
    "details",
    "payload",
    "alert",
    "event",
    "data",
)
WIDE_METRIC = re.compile(
    r"(?i)^(?:row_?count|rows|num_rows|record_count|null_?(?:rate|pct|ratio|count|fraction|share|percent).*|.*_null_(?:rate|pct|ratio|fraction|share|percent)"
    r"|duplicate_(?:rows|keys|count)|distinct_.*|sum_.*|avg_.*|mean_.*|.*_(?:count|total|sum|avg|mean))$"
)


def value(row: Row, meaning: str) -> Any:
    keys = {plain(k): k for k in reversed(list(row))}
    for name in MEANINGS[meaning]:
        if name in keys and row[keys[name]] not in (None, "", []):
            return decoded(row[keys[name]])
    words = re.compile(rf"(?:^|_)(?:{WORDS[meaning]})(?:_|$)") if meaning in WORDS else None
    for key, original in reversed(keys.items()) if words else ():
        found = row[original]
        if key in CLAIMED or not words or not words.search(key) or found in (None, "", []):
            continue
        if isinstance(found, dict) or (timestamp(found) is not None) != (meaning in TIMES):
            continue
        return decoded(found)
    for name in WRAPPERS:
        inner = row.get(name)
        if isinstance(inner, dict) and inner is not row and (found := value(inner, meaning)) is not None:
            return found
    return None


def text_of(row: Row, meaning: str) -> str | None:
    found = value(row, meaning)
    if isinstance(found, dict):
        found = found.get("name") or found.get("id") or found.get("message")
    if isinstance(found, list) and all(isinstance(i, str) for i in found):
        found = ", ".join(found)
    return None if found is None else str(found)


def moment(row: Row, *meanings: str) -> str | None:
    for meaning in meanings:
        if stamp := timestamp(value(row, meaning)):
            return stamp
    return None


def number(raw: Any) -> float | int | None:
    try:
        found = float(str(raw).replace(",", "").rstrip("%"))
    except ValueError:
        return None
    if str(raw).strip().endswith("%"):
        return found / 100
    return int(found) if found.is_integer() and "." not in str(raw) else found


def runs(rows: list[Row], source: str, into: Collected) -> None:
    for index, row in enumerate(rows):
        pipeline, task = text_of(row, "pipeline"), text_of(row, "task")
        name = task or pipeline
        started = moment(row, "start", "when") or moment(row, "end")
        if not name or not started:
            continue
        status = outcome(text_of(row, "status"))
        into.runs.append(
            {
                "run_id": text_of(row, "run") or f"{source}:{index}",
                "pipeline": pipeline or name,
                "batch": moment(row, "batch"),
                "task": name,
                "status": status,
                "attempt": int(number(value(row, "attempt")) or 1),
                "started_at": started,
                "ended_at": moment(row, "end"),
                "warehouse_job_id": text_of(row, "job"),
                "code_revision": text_of(row, "revision"),
                "region": text_of(row, "region"),
                **{key: row[key] for key in ("environment", "project") if key in row},
                **(
                    {"identity": str(ran_as)}
                    if (ran_as := row.get("service_account") or row.get("run_as"))
                    else {}
                ),
                "error": text_of(row, "error") or (text_of(row, "text") if status == "failed" else None),
            }
        )
        into.asset(name, "task")
        if pipeline and pipeline != name:
            into.asset(pipeline, "pipeline")
        for upstream in listed(
            row,
            "upstream_tasks",
            "depends_on",
            "upstream",
            "inputs",
            "input_tables",
            "input_table",
            "source_table",
            "reads",
        ):
            into.asset(upstream, "table")
            into.edge(upstream, name, "data", started)
        for output in listed(
            row,
            "outputs",
            "output_tables",
            "output_table",
            "destination",
            "target_table",
            "destination_table",
            "writes",
        ):
            into.asset(output, "table")
            into.edge(name, output, "data", started)


def listed(row: Row, *names: str) -> list[str]:
    keys = {plain(k): k for k in row}
    for name in names:
        found = decoded(row[keys[name]]) if name in keys else None
        if isinstance(found, str) and found:
            return [part.strip() for part in re.split(r"[,;]", found) if part.strip()]
        if isinstance(found, list):
            return [str(part) for part in found if isinstance(part, str)]
    return []


def change_kind_of(row: Row) -> str:
    if value(row, "permission"):
        return "identity"
    if value(row, "setting"):
        return "config"
    stated = (text_of(row, "kind") or "").lower()
    return stated or ("code" if value(row, "revision") else "change")


ACTIONS = {
    "removed": ("remove", "revoke", "delete", "unbind", "detach", "drop"),
    "added": ("add", "grant", "bind", "attach", "create"),
}


def entitlement_action(word: str | None) -> str | None:
    said = re.split(r"[^a-z]+", (word or "").lower())
    for action, stems in ACTIONS.items():
        if any(part.startswith(stem) for part in said for stem in stems):
            return action
    return word


def changes(rows: list[Row], source: str, into: Collected) -> None:
    for index, row in enumerate(rows):
        when = moment(row, "changed", "when", "start")
        target = text_of(row, "target") or text_of(row, "pipeline") or text_of(row, "task")
        if not when or not (target or value(row, "setting") or value(row, "permission")):
            continue
        library = library_of(row, target)
        files = value(row, "files")
        files = [files] if isinstance(files, str) else files if isinstance(files, list) else []
        into.deployments.append(
            {
                "deploy_id": str(
                    row.get("deploy_id") or row.get("change_id") or row.get("id") or f"{source}:{index}"
                ),
                "target": target or principal(row) or None,
                "about": " ".join(str(v) for v in row.values()),
                "kind": change_kind_of(row),
                "repo": str(row.get("repo") or row.get("repository") or "") or None,
                "revision": None if library else text_of(row, "revision"),
                "previous_revision": None if library else text_of(row, "previous"),
                "deployed_at": when,
                "files": [str(f) for f in files],
                "summary": text_of(row, "text"),
                "setting": library or text_of(row, "setting"),
                "previous_value": text_of(row, "previous") if library else value(row, "old"),
                "new_value": text_of(row, "revision") if library else value(row, "new"),
                "identity": principal(row),
                "permission": text_of(row, "permission"),
                "resource": str(row["resource"])
                if value(row, "permission") and row.get("resource")
                else None,
                "change": entitlement_action(text_of(row, "action")) if value(row, "permission") else None,
            }
        )


def library_of(row: Row, target: str | None) -> str | None:
    keys = {plain(k): k for k in row}
    name = next(
        (row[keys[k]] for k in ("package", "library", "module", "dependency") if k in keys and row[keys[k]]),
        None,
    )
    if not isinstance(name, str) or name == target or value(row, "revision") is None:
        return None
    return name


def principal(row: Row) -> str | None:
    said = text_of(row, "identity")
    return re.sub(r"(?i)^(?:serviceaccount|user|group):(?=[^:]+@)", "", said) if said else said


def column_of(raw: Any) -> Row | None:
    if isinstance(raw, str):
        return {"name": raw}
    if not isinstance(raw, dict):
        return None
    name = text_of(raw, "column") or raw.get("name")
    if not name:
        return None
    found: Row = {"name": str(name)}
    if kind := raw.get("type") or text_of(raw, "type"):
        found["type"] = str(kind)
    nullable = value(raw, "nullable")
    if nullable is not None:
        allowed = str(nullable).lower() in {"true", "yes", "nullable", "1"}
        found["mode"] = "NULLABLE" if allowed else "REQUIRED"
    return found


def add(into: Collected, file: str, key: str, row: Row) -> None:
    into.native.setdefault(file, []).append(row)
    into.native_keys.setdefault(file, key)


def schemas(rows: list[Row], source: str, into: Collected) -> None:
    for row in rows:
        table = text_of(row, "table")
        listed_columns = value(row, "columns")
        if isinstance(listed_columns, dict):
            listed_columns = [{"name": n, "type": t} for n, t in listed_columns.items() if isinstance(t, str)]
        listed_columns = listed_columns if isinstance(listed_columns, list) else []
        columns = [c for raw in listed_columns if (c := column_of(raw))]
        captured = moment(row, "sampled", "changed", "when", "start")
        if table and columns and captured:
            into.asset(table, "table")
            add(
                into,
                "schema_snapshots.json",
                "snapshots",
                {
                    "table": table,
                    "captured_at": captured,
                    "version": str(row.get("version") or captured),
                    "columns": columns,
                },
            )
        elif table and columns:
            into.undated.append((into.reading or source, table, columns))


def flat_schema(rows: list[Row], source: str, into: Collected) -> None:
    groups: dict[tuple[str, str], list[Row]] = {}
    for row in rows:
        table, column = text_of(row, "table"), column_of({**row, "name": text_of(row, "column")})
        captured = moment(row, "sampled", "changed", "when")
        if table and column and captured:
            groups.setdefault((table, captured), []).append(column)
    schemas(
        [{"table": table, "captured_at": at, "columns": columns} for (table, at), columns in groups.items()],
        source,
        into,
    )


def bare_schema(rows: list[Row], source: str, into: Collected) -> None:
    stem = re.sub(
        r"(?i)[_.\-\s]*\b(?:schema|columns?|fields)\b[_.\-\s]*", " ", re.sub(r"_", " ", source.split("/")[0])
    )
    table = plain(NAME_STAMP.sub("", re.sub(SIDES, " ", stem)))
    columns = [c for raw in rows if (c := column_of(raw))]
    if columns:
        into.undated.append((into.reading or source, table, columns))


def subject_of(row: Row) -> str | None:
    return next((found for m in ("asset", "service", "task", "pipeline") if (found := text_of(row, m))), None)


NULL_SHARE = {"null_ratio", "null_fraction", "null_share"}


def metrics(rows: list[Row], source: str, into: Collected) -> None:
    for row in rows:
        asset, at = subject_of(row), moment(row, "sampled", "when", "batch", "end")
        reading = number(value(row, "value"))
        name = text_of(row, "metric")
        if asset and at and name and reading is not None:
            into.asset(asset, "table")
            add(
                into,
                "metrics.json",
                "samples",
                {
                    "asset": asset,
                    "metric": "null_rate" if plain(name) in NULL_SHARE else plain(name),
                    "column": text_of(row, "column") or "",
                    "value": reading,
                    "batch": moment(row, "batch") or at,
                    "sampled_at": at,
                },
            )


SIDES = re.compile(r"(?i)\b(?:before|after|old|new|previous|current|prev|healthy|failing)\b")
PROVIDER_PAGE = re.compile(
    r"status_page|statuspage|provider|vendor|outage|service_(?:health|status)|(?:gcp|google|cloud)_(?:status|incident|health)"
)
COLUMN_MEASURE = re.compile(
    r"^(?P<column>\w+?)_(?P<metric>(?:null|distinct|duplicate)_(?:rate|pct|ratio|count|fraction|share|percent))$"
)


def measure_of(key: str) -> Row:
    if match := COLUMN_MEASURE.match(plain(key)):
        return {"metric": match.group("metric"), "column": match.group("column")}
    return {"metric": plain(key)}


def wide_metrics(rows: list[Row], source: str, into: Collected) -> None:
    long = []
    for row in rows:
        shared = {k: v for k, v in row.items() if not WIDE_METRIC.match(plain(k))}
        long += [
            {**shared, **measure_of(key), "value": row[key]} for key in row if WIDE_METRIC.match(plain(key))
        ]
    metrics(long, source, into)


def manifests(rows: list[Row], source: str, into: Collected) -> None:
    for index, row in enumerate(rows):
        asset, at = text_of(row, "asset"), moment(row, "sampled", "end", "when", "batch")
        expected, arrived = number(value(row, "expected_parts")), number(value(row, "arrived_parts"))
        if asset and at and expected is not None and arrived is not None:
            into.asset(asset, "table")
            add(
                into,
                "batch_manifests.json",
                "manifests",
                {
                    "manifest_id": f"{source}:{index}",
                    "asset": asset,
                    "batch": moment(row, "batch") or at,
                    "sealed_at": at,
                    "partitions_expected": int(expected),
                    "partitions_arrived": int(arrived),
                    "count_check": "passed" if arrived >= expected else "failed",
                },
            )


def lineage(rows: list[Row], source: str, into: Collected) -> None:
    for row in rows:
        before, after = text_of(row, "upstream"), text_of(row, "downstream")
        if before and after:
            into.edge(before, after, text_of(row, "kind") or "data", moment(row, "sampled", "when"))


def catalog(rows: list[Row], source: str, into: Collected) -> None:
    for row in rows:
        name = text_of(row, "asset") or text_of(row, "service") or text_of(row, "pipeline")
        if name:
            kind = (text_of(row, "kind") or into.assets.get(name) or "unknown").lower()
            into.asset(name, kind)
            into.details[name] = {
                "criticality": text_of(row, "criticality"),
                "owner": text_of(row, "owner"),
            }


def alerts(rows: list[Row], source: str, into: Collected) -> None:
    for index, row in enumerate(rows):
        fired = moment(row, "when", "start")
        resource = row.get("resource")
        name = (
            (resource.get("name") if isinstance(resource, dict) else None)
            or text_of(row, "affected")
            or text_of(row, "task")
            or text_of(row, "pipeline")
            or text_of(row, "table")
            or text_of(row, "target")
        )
        said = text_of(row, "text") or text_of(row, "rule") or row.get("name")
        if not fired or not (name or said):
            continue
        add(
            into,
            "alerts.json",
            "alerts",
            {
                "alert_id": text_of(row, "alert") or f"{source}:{index}",
                "source_event_id": text_of(row, "alert") or f"{source}:{index}",
                "fired_at": fired,
                "rule": text_of(row, "rule") or str(row.get("name") or "alert"),
                "resource": {
                    "name": str(name) if name else None,
                    "type": resource.get("type") if isinstance(resource, dict) else None,
                },
                "environment": str(row.get("environment") or row.get("env") or "unknown"),
                "severity": text_of(row, "severity") or text_of(row, "criticality"),
                "message": str(said or ""),
                **{
                    k: row[k]
                    for k in ("metric", "threshold", "comparator", "unit", "column", "batch")
                    if k in row
                },
            },
        )


def past(rows: list[Row], source: str, into: Collected) -> None:
    for index, row in enumerate(rows):
        said = [text_of(row, "text"), text_of(row, "cause"), str(row.get("resolution") or "") or None]
        add(
            into,
            "history.json",
            "incidents",
            {
                "incident_id": text_of(row, "incident") or f"{source}:{index}",
                "closed_at": moment(row, "closed", "end", "when", "start"),
                "summary": ". ".join(dict.fromkeys(s for s in said if s)),
                "failure_class": row.get("failure_class"),
            },
        )


def quotas(rows: list[Row], source: str, into: Collected) -> None:
    for row in rows:
        limit, used = number(value(row, "limit")), number(value(row, "usage"))
        service, at = text_of(row, "service") or "project", moment(row, "sampled", "when")
        if limit is not None and used is not None and at:
            into.asset(service, "service")
            name = text_of(row, "metric") or str(row.get("quota_name") or row.get("name") or "quota")
            add(
                into,
                "quota.json",
                "quotas",
                {"service": service, "metric": name, "limit": limit, "usage": used, "sampled_at": at},
            )


EVENT_ID = ("event_id", "incident_id", "id", "number", "incident", "ticket")


def health(rows: list[Row], source: str, into: Collected) -> None:
    for index, row in enumerate(rows):
        service, started = text_of(row, "service"), moment(row, "start")
        for region in (text_of(row, "region") or "").split(", ") if service and started else ():
            into.asset(str(service), "service")
            add(
                into,
                "service_health.json",
                "events",
                {
                    "event_id": str(
                        next((row[k] for k in EVENT_ID if row.get(k) not in (None, "")), f"{source}:{index}")
                    ),
                    "service": service,
                    "region": region or None,
                    "started_at": started,
                    "ended_at": moment(row, "end"),
                    "summary": text_of(row, "text"),
                },
            )


def http_status(row: Row, message: str) -> float | None:
    opening = re.match(r"\s*(?:HTTP\s*)?([45]\d\d)\b", message)
    for raw in (value(row, "code"), row.get("status"), opening and opening.group(1)):
        found = number(raw)
        if found is not None and 100 <= found < 600:
            return found
    return None


CALL_LINKS = {"request_id": "request", "trace_id": "trace", "retry_of": "retried"}


def logs(rows: list[Row], source: str, into: Collected) -> None:
    for row in rows:
        at, message = moment(row, "when", "start"), text_of(row, "text") or text_of(row, "error")
        if not at or message is None:
            continue
        service = text_of(row, "service") or text_of(row, "task") or text_of(row, "pipeline") or source
        code = http_status(row, message)
        into.asset(service, "service")
        into.logs.append(
            {
                "ts": at,
                "service": service,
                "status": int(code) if code and 100 <= code < 600 else None,
                "severity": (text_of(row, "severity") or "DEFAULT").upper().replace("WARNING", "WARN"),
                "message": message,
                **{f: v for f, meaning in CALL_LINKS.items() if (v := text_of(row, meaning))},
                "batch": text_of(row, "batch"),
                "attempt": int(number(value(row, "attempt")) or 1),
            }
        )


@dataclass(frozen=True)
class Shape:
    name: str
    needs: tuple[tuple[str, ...], ...]
    hints: tuple[str, ...]
    read: Callable[[list[Row], str, Collected], None]
    hint_required: bool = False


SHAPES: tuple[Shape, ...] = (
    Shape(
        "service incidents",
        (("service",), ("start",), ("text",), ("region",)),
        ("health", "outage", "provider", "status_page", "service_status"),
        health,
        True,
    ),
    Shape(
        "past incidents",
        (("incident",), ("cause", "closed"), ("cause", "text")),
        ("histor", "past", "postmortem", "previous", "similar", "incident"),
        past,
        True,
    ),
    Shape(
        "alerts",
        (("rule", "text"), ("when", "start")),
        ("alert", "alarm", "notification", "page", "incident", "signal"),
        alerts,
        True,
    ),
    Shape("quota use", (("limit",), ("usage",)), ("quota", "limit"), quotas),
    Shape(
        "batch completeness",
        (("expected_parts",), ("arrived_parts",)),
        ("manifest", "batch", "partition"),
        manifests,
    ),
    Shape("schema history", (("table",), ("columns",)), ("schema", "contract"), schemas),
    Shape("schema columns", (("table",), ("column",), ("type",)), ("schema", "column"), flat_schema),
    Shape(
        "a list of columns",
        (("table",), ("type",)),
        ("schema", "column", "field"),
        bare_schema,
        True,
    ),
    Shape(
        "access changes",
        (("identity",), ("permission",), ("changed", "when")),
        ("iam", "access", "audit", "permission"),
        changes,
    ),
    Shape(
        "setting changes",
        (("setting",), ("old", "new"), ("changed", "when")),
        ("config", "setting", "change"),
        changes,
    ),
    Shape(
        "measurements",
        (("asset", "service", "task", "pipeline"), ("metric",), ("value",)),
        ("metric", "quality", "profile", "check"),
        metrics,
    ),
    Shape(
        "service incidents",
        (("service",), ("start",), ("text",)),
        ("health", "outage", "provider", "status_page"),
        health,
        True,
    ),
    Shape(
        "runs",
        (("task", "pipeline"), ("status",), ("start", "when", "end")),
        ("run", "execution", "task", "job"),
        runs,
    ),
    Shape(
        "releases",
        (("target", "pipeline"), ("revision", "previous", "text"), ("changed", "when")),
        ("deploy", "release", "change", "rollout", "version", "commit"),
        changes,
        True,
    ),
    Shape("releases", (("target",), ("revision",), ("changed",)), ("deploy",), changes),
    Shape("lineage", (("upstream",), ("downstream",)), ("lineage", "depend", "edge", "graph"), lineage),
    Shape(
        "asset details",
        (("asset", "service", "pipeline"), ("criticality", "owner")),
        ("catalog", "asset", "inventory", "sla", "owner"),
        catalog,
    ),
    Shape("log entries", (("when",), ("text", "error"), ("severity", "service", "code")), ("log",), logs),
)


def carries(sample: list[Row], options: tuple[str, ...]) -> bool:
    found = sum(any(value(row, meaning) is not None for meaning in options) for row in sample)
    return found * 2 >= len(sample) and found > 0


def shape_of(rows: list[Row], label: str) -> Shape | None:
    sample = [r for r in rows[:20] if isinstance(r, dict)]
    if not sample:
        return None
    words = plain(label)
    fits = [s for s in SHAPES if all(carries(sample, need) for need in s.needs)]
    named = [s for s in fits if any(hint in words for hint in s.hints)]
    return next(iter(named), None) or next((s for s in fits if not s.hint_required), None)


ABOUT = {"runs": "task", "schema history": "table", "measurements": "asset"}


def shape_about(rows: list[Row], subject: str) -> tuple[Shape | None, list[Row]]:
    for shape in SHAPES:
        if meaning := ABOUT.get(shape.name):
            named = [{meaning: subject} | row for row in rows]
            if all(carries(named[:20], need) for need in shape.needs):
                return shape, named
    return None, rows


def is_wide(rows: list[Row]) -> bool:
    row = next((r for r in rows if isinstance(r, dict)), {})
    return any(WIDE_METRIC.match(plain(k)) for k in row) and value(row, "asset") is not None


def sections(data: Any, label: str) -> list[tuple[str, list[Row]]]:
    if isinstance(data, list):
        return [(label, [r for r in data if isinstance(r, dict)])] if data else []
    if not isinstance(data, dict):
        return []
    if text_of(data, "table") and isinstance(value(data, "columns"), list):
        return [(label, [data])]
    found: list[tuple[str, list[Row]]] = []
    for key, item in data.items():
        if isinstance(item, list) and item and isinstance(item[0], dict):
            found.append((f"{label}/{key}", [r for r in item if isinstance(r, dict)]))
        elif pairs := linked(plain(key), item):
            found.append((f"{label}/{key}", pairs))
        elif isinstance(item, dict):
            found += sections(item, f"{label}/{key}") or [(f"{label}/{key}", [item])]
    return found or [(label, [data])]


def lines_in(data: Any, label: str) -> list[tuple[str, str]]:
    if isinstance(data, dict):
        return [found for key, item in data.items() for found in lines_in(item, f"{label}/{key}")]
    if isinstance(data, list) and data and all(isinstance(i, str) for i in data):
        return [(label, "\n".join(data))]
    return [(label, data)] if isinstance(data, str) and "\n" in data else []


def generic(data: Any, label: str, into: Collected) -> bool:
    read = False
    for name, text in lines_in(data, label):
        entries, _ = log_entries(text)
        service = re.sub(r"(?i)[_\s]*(?:logs?|lines|output|tail)$", "", name.rsplit("/", 1)[-1]) or label
        into.logs += [e | {"service": service, "request_id": f"{name}:{n}"} for n, e in enumerate(entries, 1)]
        if entries:
            into.asset(service, "service")
            into.notes.append(f"{name}: read as log lines")
            read = True
    if whole := whole_document(data, label, into):
        into.notes.append(f"{label}: read as {whole}")
        return True
    for name, told in sections(data, label):
        rows = rows_as_told(told, value)
        section = name.rsplit("/", 1)[-1]

        shape = shape_of(rows, "outage") if PROVIDER_PAGE.search(plain(name)) else None
        shape = shape or shape_of(rows, section) or shape_of(rows, name)
        if shape is None and (subject := subject_from(name)):
            shape, rows = shape_about(rows, subject)
        if is_wide(rows) and (shape is None or shape.name in {"asset details", "log entries", "runs"}):
            wide_metrics(rows, name, into)
            into.notes.append(f"{name}: read as measurements by its column names")
        elif shape is not None:
            shape.read(rows, name, into)
            into.notes.append(f"{name}: read as {shape.name} by its column names")
        elif isinstance(data, list) and all(
            1 < len(r) <= 4 and all(isinstance(v, str) for v in r.values()) for r in rows
        ):
            into.relations.append((name, rows))
        else:
            into.unread.append(f"{name}: no known kind of record matches its columns")
            continue
        read = True
    if not read and isinstance(data, dict) and carries([event := flattened(data)], ("rule", "text")):
        shape = shape_of([event], label) or shape_of(
            [event], "alert" if ALERTING.search(str(data)) else label
        )
        if shape is not None and shape.name == "alerts":
            into.unread.clear()
            shape.read([event], label, into)
            into.notes.append(f"{label}: read as one alert, from the fields in its layers")
            read = True
    if not read and ticket(data, into):
        into.unread.clear()
        into.notes.append(f"{label}: read as a ticket, which is a report and not evidence")
        read = True
    return read


ALERTING = re.compile(r"(?i)\b(?:incident|alert|alarm|firing|triggered)\b")


def whole_document(data: Any, label: str, into: Collected) -> str | None:
    if outages := status_page(data):
        health(outages, label, into)
        return "a provider's status page"
    if points := series(data):
        metrics(points, label, into)
        return "a series of measurements"
    rows = [r for r in (data if isinstance(data, list) else [data]) if isinstance(r, dict)]
    if rows and (talk := conversation(rows)):
        into.readme = "\n".join([into.readme, *(said for _, said in talk)]).strip()
        into.told_at.append(max(at for at, _ in talk))
        return "messages between people, which are notes and not evidence"
    if rows and any(patches(r) for r in rows):
        for number, row in enumerate(rows):
            code_host_change(row, f"{label}:{number}", into)
        return "code changes with their diffs"
    return None


def code_host_change(row: Row, source: str, into: Collected) -> None:
    flat = flattened(row)
    at = timestamp(flat.get("merged_at")) or moment(row, "changed", "when") or moment(flat, "changed", "when")
    sha = str(flat.get("merge_commit_sha") or flat.get("sha") or flat.get("id") or "")[:12] or None
    said = str(flat.get("title") or flat.get("message") or "")
    changed = [c for _, text in patches(row) for c in file_changes(text)]
    into.deployments.append(
        {
            "deploy_id": f"commit-{sha or source}",
            "target": None,
            "about": "\n".join([*(c.path for c in changed), said]),
            "kind": "commit",
            "revision": sha,
            "deployed_at": at,
            "files": [c.path for c in changed],
            "summary": said[:600],
        }
    )
    record_changes(changed, sha=sha, parent=None, date=at, summary=said, source=source, into=into)
