import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from tracer.common.readings import outcome, timestamp
from tracer.common.timeutil import iso

NATIVE_FILES = {
    "alerts.json",
    "policy.json",
    "catalog.json",
    "freshness.json",
    "metrics.json",
    "pipeline_runs.json",
    "batch_manifests.json",
    "warehouse_jobs.json",
    "schema_snapshots.json",
    "deployments.json",
    "contracts.json",
    "lineage.json",
    "consumers.json",
    "api_attempts.jsonl",
    "service_health.json",
    "quota.json",
    "history.json",
    "references.json",
}
LEVELS = r"TRACE|DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|SEVERE|CRITICAL|FATAL|ALERT|EMERG(?:ENCY)?"
LOG_LINE = re.compile(
    r"^\[?(?P<ts>(?:\d{4}-\d{2}-\d{2}|\d{4}/\d{2}/\d{2}|\d{2}/\d{2}/\d{2})[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
    r"(?:\s?(?:Z|UTC|[+-]\d{2}:?\d{2}))?)\]?"
    rf"\s*(?:\[?(?P<level>(?:{LEVELS})\b)\]?)?"
    r"[\s:|-]*(?P<msg>.*)$",
    re.IGNORECASE,
)

LATE_LEVEL = re.compile(
    rf"^(?:\{{[^}}]*\}}|\[[^\]]*\]|[\w.$/\-]+)[\s:|-]+\[?(?P<level>{LEVELS})\]?[\s:|-]+(?P<msg>.*)$"
)
STATUS_IN_TEXT = re.compile(r"(?:\b(?:status(?:_code)?|code|HTTP/\d(?:\.\d)?\"?)[=: ]+|\" )([1-5]\d\d)\b")
COMMIT = re.compile(r"^commit ([0-9a-f]{7,40})\b", re.MULTILINE)
GIT_DATES = ("%a %b %d %H:%M:%S %Y %z", "%Y-%m-%d %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %z")
NAME_STATUS = re.compile(r"^(?:[AMDRTC]\d*\t(?:\S+\t)?(?P<path>\S+)|\s?(?P<stat>\S+)\s+\|\s+\d+)")
AIRFLOW_STATUS = {"up_for_retry": "failed", "shutdown": "failed", "removed": "skipped"}
GENERIC_LOG_NAMES = {"git_log", "gitlog", "log", "commits", "history", "changes", "git"}

NAME_STAMP = re.compile(
    r"(?i)[\s._\-]*(?:\d{4}-?\d{2}-?\d{2}(?:T[\d:\-]*Z?)?|attempt[\s._=\-]*\d+|run[\s._\-]*\d+)"
)


RAN_AS = ("user_email", "principal_email", "service_account")
TASK_LABELS = ("airflow-task", "task_id", "task", "dag_task")


@dataclass
class Collected:
    runs: list[dict[str, Any]] = field(default_factory=list)
    jobs: list[dict[str, Any]] = field(default_factory=list)
    logs: list[dict[str, Any]] = field(default_factory=list)
    deployments: list[dict[str, Any]] = field(default_factory=list)
    edges: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    native: dict[str, list[Any]] = field(default_factory=dict)
    native_keys: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    details: dict[str, dict[str, Any]] = field(default_factory=dict)
    code: dict[str, str] = field(default_factory=dict)
    patched: list[tuple[str, str | None, str | None, str, str]] = field(default_factory=list)
    undated: list[tuple[str, str, list[dict[str, Any]]]] = field(default_factory=list)
    relations: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    told_at: list[str] = field(default_factory=list)
    told_severity: str = ""
    reading: str = ""
    readme: str = ""
    projects: set[str] = field(default_factory=set)

    def edge(self, source: str, target: str, kind: str, observed_at: str | None) -> None:
        if source and target and source != target:
            self.edges.setdefault(
                (source, target),
                {"from": source, "to": target, "kind": kind, "verified": True, "observed_at": observed_at},
            )

    def asset(self, name: str, kind: str) -> None:
        self.assets.setdefault(name, kind)


def pick(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        current: Any = row
        for part in name.split("."):
            current = current.get(part) if isinstance(current, dict) else None
        if current not in (None, ""):
            return current
        if row.get(name) not in (None, ""):
            return row[name]
    return None


def decoded(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def has_offset(value: Any) -> bool:
    return isinstance(value, str) and bool(re.search(r"(Z|[+-]\d{2}:?\d{2}|UTC)$", value.strip()))


def unused(row: dict[str, Any], used: set[str]) -> set[str]:
    return {key for key in row if key.split(".")[0] not in used}


def delimited(text: str) -> list[Any]:
    text = text.lstrip("\ufeff")
    header = next((line for line in text.splitlines() if line.strip()), "")
    mark = max(",;\t|", key=header.count)
    return [
        {str(k).strip(): v for k, v in row.items() if k is not None}
        for row in csv.DictReader(io.StringIO(text), delimiter=mark)
    ]


def rows_of(path: Path, text: str) -> list[Any] | None:
    suffix = path.suffix.lower()
    if suffix in {".csv", ".tsv", ".psv"}:
        return delimited(text)
    if suffix in {".jsonl", ".ndjson"}:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if suffix != ".json":
        return None
    data = json.loads(text)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
        return lists[0] if len(lists) == 1 else [data]
    return None


def kind_of_rows(rows: list[Any]) -> str | None:
    sample = [r for r in rows[:20] if isinstance(r, dict)]
    if not sample:
        return None
    keys = set().union(*(r.keys() for r in sample))
    if "logName" in keys or {"insertId", "timestamp"} <= keys or {"protoPayload", "timestamp"} <= keys:
        return "cloud_logging"
    if {"dag_id", "task_id"} <= keys:
        return "airflow"
    if all(isinstance(r.get("jobReference"), dict) for r in sample):
        return "bigquery_jobs"
    if keys & {"job_id", "jobId"} and keys & {
        "creation_time",
        "creationTime",
        "start_time",
        "state",
        "error_result",
    }:
        return "bigquery_jobs"
    return None


def cloud_logging(rows: list[dict[str, Any]], source: str, into: Collected) -> None:
    extra: set[str] = set()
    for index, entry in enumerate(rows):
        labels = pick(entry, "resource.labels") or {}
        service = (
            pick(entry, "labels.task-id", "labels.service", "jsonPayload.service")
            or next(
                (
                    labels[k]
                    for k in (
                        "service_name",
                        "function_name",
                        "job_name",
                        "container_name",
                        "pod_name",
                        "instance_id",
                    )
                    if labels.get(k)
                ),
                None,
            )
            or pick(entry, "resource.type")
            or "unknown-service"
        )
        payload: dict[str, Any] = entry["jsonPayload"] if isinstance(entry.get("jsonPayload"), dict) else {}
        message = pick(
            entry, "textPayload", "protoPayload.status.message", "protoPayload.methodName"
        ) or next((payload[k] for k in ("message", "msg", "error", "event") if payload.get(k)), None)
        if message is None and payload:
            message = json.dumps(payload, sort_keys=True)[:2000]
        status = pick(
            entry,
            "httpRequest.status",
            "jsonPayload.status",
            "jsonPayload.status_code",
            "jsonPayload.httpStatus",
        )
        latency = str(pick(entry, "httpRequest.latency") or "")
        if labels.get("project_id"):
            into.projects.add(str(labels["project_id"]))
        into.asset(str(service), "service")
        into.logs.append(
            {
                "ts": timestamp(entry.get("timestamp") or entry.get("receiveTimestamp")),
                "service": str(service),
                "status": int(status) if str(status or "").isdigit() else None,
                "severity": str(entry.get("severity") or "DEFAULT").upper(),
                "message": str(message or ""),
                "request_id": str(entry.get("insertId") or f"{source}:{index}"),
                **({"trace_id": str(entry["trace"])} if entry.get("trace") else {}),
                "attempt": 1,
                "latency_ms": round(float(latency[:-1]) * 1000)
                if latency.endswith("s") and latency[:-1].replace(".", "").isdigit()
                else None,
            }
        )
        extra |= unused(
            entry,
            {
                "timestamp",
                "receiveTimestamp",
                "resource",
                "labels",
                "jsonPayload",
                "textPayload",
                "protoPayload",
                "httpRequest",
                "severity",
                "insertId",
                "logName",
            },
        )
    if extra:
        into.notes.append(f"{source}: Cloud Logging fields not used: {', '.join(sorted(extra))}")


def table_name(value: Any) -> str | None:
    value = decoded(value)
    if isinstance(value, dict):
        parts = [
            value.get("dataset_id") or value.get("datasetId"),
            value.get("table_id") or value.get("tableId"),
        ]
        return ".".join(str(p) for p in parts if p) or None
    return str(value).split(":")[-1] if value else None


def label_map(value: Any) -> dict[str, str]:
    value = decoded(value)
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    if isinstance(value, list):
        return {str(i.get("key")): str(i.get("value")) for i in value if isinstance(i, dict)}
    return {}


def running_at(moment: str, into: Collected) -> set[str]:
    return {
        str(r["task"])
        for r in into.runs
        if r.get("ended_at") and str(r["started_at"]) <= moment <= str(r["ended_at"])
    }


def api_job(job: dict[str, Any]) -> dict[str, Any]:
    """One job as the BigQuery Jobs API returns it, in the flat shape of INFORMATION_SCHEMA.JOBS."""
    told, settings, status, reference = (
        value if isinstance(value := job.get(key), dict) else {}
        for key in ("statistics", "configuration", "status", "jobReference")
    )
    query = told.get("query") or {}
    work: dict[str, Any] = next(
        (settings[k] for k in ("query", "load", "copy", "extract") if settings.get(k)), {}
    )
    sources = work.get("sourceTables") or ([work["sourceTable"]] if work.get("sourceTable") else [])
    return {
        "job_id": str(reference.get("jobId")),
        "project_id": reference.get("projectId"),
        "location": reference.get("location"),
        "creation_time": told.get("creationTime"),
        "start_time": told.get("startTime"),
        "end_time": told.get("endTime"),
        "state": status.get("state") or job.get("state"),
        "error_result": status.get("errorResult") or job.get("errorResult"),
        "labels": settings.get("labels") or {},
        "referenced_tables": [*(query.get("referencedTables") or []), *sources],
        "destination_table": query.get("ddlTargetTable") or work.get("destinationTable"),
        "user_email": job.get("user_email"),
    }


def bigquery_jobs(rows: list[dict[str, Any]], source: str, into: Collected, airflow_tasks: set[str]) -> None:
    extra: set[str] = set()
    for given in rows:
        row = api_job(given) if isinstance(given.get("jobReference"), dict) else given
        job_id = str(pick(row, "job_id", "jobId"))
        error = decoded(pick(row, "error_result", "errorResult")) or {}
        if not isinstance(error, dict):
            error = {"message": str(error)}
        reason = error.get("reason") or pick(
            row, "error_result.reason", "error_result_reason", "error_reason"
        )
        message = error.get("message") or pick(
            row, "error_result.message", "error_result_message", "error_message", "error"
        )
        state = str(pick(row, "state", "status") or "DONE").upper()
        failed = bool(reason or message) or outcome(state) == "failed"
        status = "FAILED" if failed else ("DONE" if outcome(state) == "success" else state)
        labels = {k: str(row[k]) for k in ("task_id", "dag_id") if row.get(k)} | label_map(
            pick(row, "labels")
        )
        destination = table_name(pick(row, "destination_table", "destinationTable"))
        referenced = [
            t
            for t in (
                table_name(r) for r in decoded(pick(row, "referenced_tables", "referencedTables")) or []
            )
            if t
        ]
        task = next((labels[k] for k in TASK_LABELS if labels.get(k)), None) or str(
            pick(row, "job_name", "task_name", "query_name", "name")
            or (f"bq:{destination}" if destination else f"bq:{job_id}")
        )
        created = timestamp(pick(row, "creation_time", "creationTime", "start_time"))
        if task == f"bq:{job_id}" and created and len(during := running_at(created, into)) == 1:
            [task] = during
        ended = timestamp(pick(row, "end_time", "endTime"))
        if pick(row, "project_id"):
            into.projects.add(str(pick(row, "project_id")))
        into.jobs.append(
            {
                "job_id": job_id,
                "task": task,
                "state": status,
                "created_at": created,
                "started_at": timestamp(pick(row, "start_time", "startTime")),
                "ended_at": ended,
                **{key: row[key] for key in ("environment", "project") if key in row},
                "error": {"reason": reason, "message": message, "location": error.get("location")}
                if status == "FAILED"
                else None,
                "referenced_tables": referenced,
                "destination_table": destination,
                **({"identity": str(ran_as)} if (ran_as := pick(row, *RAN_AS)) else {}),
            }
        )
        into.asset(task, "task")
        for table in [*referenced, *([destination] if destination else [])]:
            into.asset(table, "table")
        for table in referenced:
            into.edge(table, task, "data", ended or created)
        if destination:
            into.edge(task, destination, "data", ended or created)
        if task not in airflow_tasks:
            into.runs.append(
                {
                    "run_id": job_id,
                    "pipeline": labels.get("dag_id") or labels.get("airflow-dag") or "bigquery",
                    "batch": created,
                    "task": task,
                    "status": "failed"
                    if status == "FAILED"
                    else ("success" if status == "DONE" else status.lower()),
                    "attempt": 1,
                    "started_at": timestamp(pick(row, "start_time", "startTime")) or created,
                    "ended_at": ended,
                    "warehouse_job_id": job_id,
                    "region": pick(row, "location", "region"),
                    "error": message or reason,
                }
            )
        extra |= unused(
            row,
            {
                "job_id",
                "jobId",
                "task_id",
                "dag_id",
                *RAN_AS,
                "error_result",
                "errorResult",
                "state",
                "labels",
                "destination_table",
                "destinationTable",
                "referenced_tables",
                "referencedTables",
                "creation_time",
                "creationTime",
                "start_time",
                "startTime",
                "end_time",
                "endTime",
                "project_id",
                "statement_type",
                "status",
                "error",
                "error_reason",
                "error_message",
                "job_name",
                "task_name",
                "query_name",
                "name",
                "location",
                "region",
            },
        )
    into.notes.append(f"{source}: runs for jobs without an orchestrator task are taken from the job records")
    if extra:
        into.notes.append(f"{source}: BigQuery job fields not used: {', '.join(sorted(extra))}")


def bundle_version(row: dict[str, Any]) -> Any:
    version = decoded(row.get("dag_version"))
    return (version.get("bundle_version") if isinstance(version, dict) else None) or row.get("bundle_version")


def airflow(rows: list[dict[str, Any]], source: str, into: Collected) -> None:
    extra: set[str] = set()
    for row in rows:
        task, dag = str(row["task_id"]), str(row["dag_id"])
        state = str(row.get("state") or "none").lower()
        said = pick(row, "error", "exception", "log_excerpt", "error_message", "exception_message", "log")
        batch = timestamp(pick(row, "logical_date", "execution_date", "data_interval_start"))
        upstream = decoded(row.get("upstream_task_ids")) or []
        if isinstance(upstream, str):
            upstream = [u.strip() for u in upstream.split(",") if u.strip()]
        into.runs.append(
            {
                "run_id": str(row.get("run_id") or f"{dag}:{batch or timestamp(row.get('start_date'))}"),
                "pipeline": dag,
                "batch": batch,
                "task": task,
                "status": AIRFLOW_STATUS.get(state, state),
                "attempt": int(row.get("try_number") or 1),
                "started_at": timestamp(row.get("start_date")) or batch,
                "ended_at": timestamp(row.get("end_date")),
                "upstream_failed": [],
                "error": said,
                **({"code_revision": str(revision)} if (revision := bundle_version(row)) else {}),
            }
        )
        into.asset(task, "task")
        into.asset(dag, "pipeline")
        for name in upstream:
            into.edge(str(name), task, "control", batch)
        for key, outgoing in (("inlets", False), ("outlets", True)):
            for table in decoded(row.get(key)) or []:
                into.asset(str(table), "table")
                into.edge(task, str(table), "data", batch) if outgoing else into.edge(
                    str(table), task, "data", batch
                )
        extra |= unused(
            row,
            {
                "task_id",
                "dag_id",
                "state",
                "logical_date",
                "execution_date",
                "data_interval_start",
                "upstream_task_ids",
                "run_id",
                "try_number",
                "start_date",
                "end_date",
                "error",
                "exception",
                "log_excerpt",
                "error_message",
                "exception_message",
                "log",
                "inlets",
                "outlets",
                "dag_version",
                "bundle_version",
            },
        )
    if extra:
        into.notes.append(f"{source}: task-instance fields not used: {', '.join(sorted(extra))}")


def git_date(value: str) -> str | None:
    for pattern in GIT_DATES:
        try:
            return iso(datetime.strptime(value.strip(), pattern))
        except ValueError:
            continue
    return timestamp(value)


def log_time(raw: str) -> str | None:
    if "/" in raw[:9]:
        date, clock = re.split(r"[T ]", raw, maxsplit=1)
        date = date.replace("/", "-")
        raw = f"{date if len(date) == 10 else '20' + date} {clock}"
    return timestamp(raw)


def log_entries(text: str) -> tuple[list[dict[str, Any]], bool]:
    entries: list[dict[str, Any]] = []
    naive = False
    for line in text.splitlines():
        match = LOG_LINE.match(line)
        if match and (ts := log_time(match.group("ts"))):
            naive = naive or not has_offset(match.group("ts"))
            level, message = match.group("level"), match.group("msg").strip()
            if level is None and (late := LATE_LEVEL.match(message)):
                level, message = late.group("level"), late.group("msg").strip()
            status = STATUS_IN_TEXT.search(message)
            entries.append(
                {
                    "ts": ts,
                    "status": int(status.group(1)) if status else None,
                    "severity": (level or "DEFAULT").upper().replace("WARNING", "WARN"),
                    "message": message,
                    "attempt": 1,
                }
            )
        elif entries and line.strip() and len(entries[-1]["message"]) < 4000:
            entries[-1]["message"] += "\n" + line.rstrip()
    return entries, naive


def text_log(text: str, path: Path, into: Collected) -> int:
    service = NAME_STAMP.sub("", path.stem) or path.stem
    entries, naive = log_entries(text)
    into.logs += [
        entry | {"service": service, "request_id": f"{path.name}:{number}"}
        for number, entry in enumerate(entries, 1)
    ]
    if entries:
        into.asset(service, "service")
        if naive:
            into.notes.append(f"{path.name}: timestamps without an offset were read as UTC")
    return len(entries)
