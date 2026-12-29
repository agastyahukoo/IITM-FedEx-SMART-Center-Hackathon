from functools import partial
from typing import Annotated, Any
from urllib.parse import quote

from pydantic import Field

from tracer.common.readings import timestamp
from tracer.common.timeutil import iso
from tracer.gateway.connectors.base import Connector, Part, Place, Resources, Row, items_of, millis
from tracer.gateway.connectors.client import Operation, Reply
from tracer.ingest.exports import audit_changes
from tracer.ingest.formats import Collected, bigquery_jobs, cloud_logging, label_map, table_name

CloudProject = Annotated[str, Field(pattern=r"^[a-z][a-z0-9\-]{4,61}[a-z0-9]$")]
Dataset = Annotated[str, Field(pattern=r"^[A-Za-z0-9_]+$", max_length=1024)]
LogName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_./%\-]+$", max_length=512)]
ResourceType = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_./]+$", max_length=100)]
CONSOLE = "https://console.cloud.google.com"
ORCHESTRATED = ("airflow-task", "task_id", "task", "dag_task")
MAX_TABLES = 40

JOBS = Operation("BigQuery job list", "/bigquery/v2/projects/{project}/jobs")
TABLE = Operation("BigQuery table", "/bigquery/v2/projects/{project}/datasets/{dataset}/tables/{table}")
TABLES = Operation("BigQuery table list", "/bigquery/v2/projects/{project}/datasets/{dataset}/tables")
ENTRIES = Operation("Cloud Logging entries", "/v2/entries:list", "POST")


class BigQueryResources(Resources):
    cloud_project: CloudProject
    datasets: list[Dataset] = Field(min_length=1, max_length=200)
    all_users: bool = True


class LoggingResources(Resources):
    cloud_project: CloudProject
    logs: list[LogName] = Field(min_length=1, max_length=50)
    resource_types: list[ResourceType] = Field(default_factory=list, max_length=50)
    severity: str = Field(default="WARNING", pattern=r"^(DEFAULT|DEBUG|INFO|NOTICE|WARNING|ERROR|CRITICAL)$")
    audit: bool = True


def next_token(reply: Reply, _: Row) -> Row | None:
    token = reply.data.get("nextPageToken") if isinstance(reply.data, dict) else None
    return {"pageToken": str(token)} if token else None


def columns_of(schema: Any, prefix: str = "") -> list[Row]:
    found: list[Row] = []
    for item in (schema or {}).get("fields") or []:
        name = f"{prefix}{item['name']}"
        found.append({"name": name, "type": item.get("type"), "mode": item.get("mode") or "NULLABLE"})
        if item.get("fields"):
            found += columns_of(item, f"{name}.")
    return found


class BigQuery(Connector):
    provider = "bigquery"
    versions = ("v2",)
    resources = BigQueryResources

    def parts(self) -> list[Part]:
        self.tables: dict[str, None] = {}
        return [
            Part("jobs", ("warehouse_job", "task_run", "lineage_edge", "asset_catalog"), self.jobs),
            Part("table schemas", ("schema_snapshot", "asset_catalog"), self.schemas),
        ]

    def inside(self, table: Any) -> bool:
        return (
            isinstance(table, dict)
            and table.get("projectId") == self.asked.cloud_project
            and table.get("datasetId") in self.asked.datasets
        )

    def jobs(self) -> None:
        params = {
            "projection": "full",
            "allUsers": str(self.asked.all_users).lower(),
            "minCreationTime": millis(self.window.start),
            "maxCreationTime": millis(self.window.end),
            "maxResults": 200,
        }
        outside = 0
        try:
            for reply in self.client.pages(JOBS, next_token, {"project": self.asked.cloud_project}, params):
                for job in items_of(reply.data, "jobs", JOBS):
                    outside += not self.job(job, reply)
                if isinstance(reply.data, dict) and reply.data.get("unreachable"):
                    self.note("jobs: some locations did not answer, so jobs may be missing")
        finally:
            if outside:
                self.note(f"{outside} jobs use no approved dataset and were left out")
            self.note("the text of the queries was not kept")

    def job(self, job: Row, reply: Reply) -> bool:
        told = job.get("statistics") or {}
        settings = job.get("configuration") or {}
        query = told.get("query") or {}
        work: Row = next((settings[k] for k in ("query", "load", "copy", "extract") if settings.get(k)), {})
        destination = query.get("ddlTargetTable") or work.get("destinationTable")
        read = [
            *(query.get("referencedTables") or []),
            *(work.get("sourceTables") or ([work["sourceTable"]] if work.get("sourceTable") else [])),
        ]
        named = [t for t in [destination, *read] if t]
        if not any(self.inside(t) for t in named):
            return False
        inside = [t for t in read if self.inside(t)]
        if len(inside) < len(read):
            self.note("tables outside the approved datasets are not named")
        reference = job.get("jobReference") or {}
        status = job.get("status") or {}
        labels = {str(k): str(v) for k, v in (settings.get("labels") or {}).items()}
        name = str(reference["jobId"])
        row: Row = {
            "job_id": name,
            "creation_time": timestamp(told.get("creationTime")),
            "start_time": timestamp(told.get("startTime")),
            "end_time": timestamp(told.get("endTime")),
            "state": status.get("state") or job.get("state"),
            "error_result": status.get("errorResult") or job.get("errorResult"),
            "labels": labels,
            "referenced_tables": inside,
            "location": reference.get("location"),
        }
        if self.inside(destination):
            row["destination_table"] = destination
        tasks = {v for k in ORCHESTRATED if (v := label_map(labels).get(k))}
        for table in [destination, *inside]:
            if self.inside(table) and (known := table_name(table)):
                self.tables.setdefault(known)
        location = f"{reference.get('location')}:" if reference.get("location") else ""
        url = f"{CONSOLE}/bigquery?project={self.asked.cloud_project}&j=bq:{location}{quote(name)}&page=queryresults"
        place = Place("jobs.list", self.asked.cloud_project, name, url)
        self.convert(place, reply, lambda into: bigquery_jobs([row], "bigquery", into, tasks))
        return True

    def schemas(self) -> None:
        for number, name in enumerate(self.tables):
            if number >= MAX_TABLES:
                self.note(f"schemas were read for the first {MAX_TABLES} of {len(self.tables)} tables")
                break
            dataset, _, table = name.partition(".")
            self.attempt(f"schema of {name}", self.schema, dataset, table)
        for dataset in self.asked.datasets:
            self.attempt(f"snapshots in {dataset}", self.snapshots, dataset)

    def table(self, dataset: str, table: str) -> Reply:
        place = {"project": self.asked.cloud_project, "dataset": dataset, "table": table}
        return self.client.read(TABLE, place, {"view": "BASIC"})

    def place_of(self, operation: str, dataset: str, table: str, revision: str | None) -> Place:
        cloud = self.asked.cloud_project
        url = f"{CONSOLE}/bigquery?project={cloud}&ws=!1m5!1m4!4m3!1s{cloud}!2s{dataset}!3s{quote(table)}"
        return Place(operation, f"{cloud}.{dataset}", table, url, revision)

    def schema(self, dataset: str, table: str) -> None:
        reply = self.table(dataset, table)
        changed = timestamp(reply.data.get("lastModifiedTime"))
        name = f"{dataset}.{table}"
        place = self.place_of("tables.get", dataset, table, str(reply.data.get("etag") or "") or None)
        kind = str(reply.data.get("type") or "TABLE")
        self.add("asset_catalog", {"name": name, "type": "view" if "VIEW" in kind else "table"}, place, reply)
        if changed is None or changed > iso(self.window.end):
            self.note(f"{name} changed after the alert, so its schema at that time is not known")
            return
        row = {
            "table": name,
            "captured_at": changed,
            "version": str(reply.data.get("etag") or changed),
            "columns": columns_of(reply.data.get("schema")),
        }
        self.add("schema_snapshot", row, place, reply)

    def snapshots(self, dataset: str) -> None:
        place = {"project": self.asked.cloud_project, "dataset": dataset}
        for reply in self.client.pages(TABLES, next_token, place, {"maxResults": 500}):
            for item in items_of(reply.data, "tables", TABLES):
                if item.get("type") != "SNAPSHOT":
                    continue
                name = str(item["tableReference"]["tableId"])
                self.attempt(f"snapshot {name}", self.snapshot, dataset, name)

    def snapshot(self, dataset: str, name: str) -> None:
        reply = self.table(dataset, name)
        told = reply.data.get("snapshotDefinition") or {}
        base, taken = told.get("baseTableReference"), timestamp(told.get("snapshotTime"))
        original = table_name(base) if self.inside(base) else None
        if original is None or taken is None or original not in self.tables:
            return
        row = {
            "table": original,
            "captured_at": taken,
            "version": name,
            "columns": columns_of(reply.data.get("schema")),
        }
        self.add("schema_snapshot", row, self.place_of("tables.get", dataset, name, name), reply)


class CloudLogging(Connector):
    provider = "cloud_logging"
    versions = ("v2",)
    resources = LoggingResources

    def parts(self) -> list[Part]:
        found = [Part("log entries", ("service_log", "asset_catalog"), self.entries)]
        if self.asked.audit:
            found.append(Part("audit log changes", ("deployment_event",), self.changes))
        return found

    def ask(self, only: list[str]) -> Row:
        clauses = [
            f'timestamp>="{iso(self.window.start)}"',
            f'timestamp<="{iso(self.window.end)}"',
            *only,
        ]
        return {
            "resourceNames": [f"projects/{self.asked.cloud_project}"],
            "filter": " AND ".join(clauses),
            "orderBy": "timestamp desc",
            "pageSize": 500,
        }

    def log_name(self, name: str) -> str:
        return f"projects/{self.asked.cloud_project}/logs/{quote(name, safe='%')}"

    def either(self, field: str, names: list[str]) -> str:
        return "(" + " OR ".join(f'{field}="{name}"' for name in names) + ")"

    def entries(self) -> None:
        only = [
            self.either("logName", [self.log_name(n) for n in self.asked.logs]),
            f"severity>={self.asked.severity}",
        ]
        if self.asked.resource_types:
            only.append(self.either("resource.type", self.asked.resource_types))
        self.note(f"only entries of severity {self.asked.severity} or higher were asked for")
        approved = {self.log_name(n) for n in self.asked.logs}
        for reply in self.client.pages(ENTRIES, next_token, body=self.ask(only)):
            for entry in items_of(reply.data, "entries", ENTRIES):
                if entry.get("logName") in approved:
                    self.entry(entry, reply)

    def changes(self) -> None:
        name = self.log_name("cloudaudit.googleapis.com/activity")
        only = [f'logName="{name}"', 'protoPayload.methodName:("setIamPolicy" OR "SetIamPolicy")']
        for reply in self.client.pages(ENTRIES, next_token, body=self.ask(only)):
            for entry in items_of(reply.data, "entries", ENTRIES):
                if entry.get("logName") == name:
                    mark = str(entry.get("insertId"))
                    self.convert(
                        self.place_of(entry),
                        reply,
                        partial(self.policy, entry, mark),
                    )

    @staticmethod
    def policy(entry: Row, mark: str, into: Collected) -> None:
        audit_changes([entry], mark, into)

    def place_of(self, entry: Row) -> Place:
        mark = str(entry.get("insertId") or "")
        told = entry.get("resource") or {}
        labels = told.get("labels") or {}
        about = "/".join(str(v) for k, v in sorted(labels.items()) if k != "project_id")
        query = quote(f'insertId="{mark}"', safe="")
        url = f"{CONSOLE}/logs/query;query={query}?project={self.asked.cloud_project}"
        resource = "/".join(p for p in (str(told.get("type") or ""), about) if p)
        return Place("entries.list", resource or self.asked.cloud_project, mark, url)

    def entry(self, entry: Row, reply: Reply) -> None:
        self.convert(self.place_of(entry), reply, lambda into: cloud_logging([entry], "cloud_logging", into))
