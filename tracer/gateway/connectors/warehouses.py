from typing import Annotated, Any

from pydantic import Field

from tracer.common.readings import timestamp
from tracer.common.timeutil import iso
from tracer.gateway.connectors.base import Connector, Part, Place, Resources, Row, items_of, millis
from tracer.gateway.connectors.client import Operation, Reply
from tracer.ingest.formats import Collected

SchemaPath = Annotated[
    str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*$", max_length=511)
]
TablePath = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+$", max_length=767)
]
LISTED = 1000

SNOW_TABLES = Operation("Snowflake tables", "/api/v2/databases/{database}/schemas/{schema}/tables")
SNOW_TABLE = Operation("Snowflake table", "/api/v2/databases/{database}/schemas/{schema}/tables/{name}")
SNOW_TASKS = Operation("Snowflake tasks", "/api/v2/databases/{database}/schemas/{schema}/tasks")
JOB_RUNS = Operation("Databricks job runs", "/api/2.2/jobs/runs/list")
RUN_OUTPUT = Operation("Databricks run output", "/api/2.2/jobs/runs/get-output")
CATALOG_TABLE = Operation("Databricks table", "/api/2.1/unity-catalog/tables/{table}")

RESULTS = {
    "SUCCESS": "success",
    "SUCCESS_WITH_FAILURES": "success",
    "SKIPPED": "skipped",
    "EXCLUDED": "skipped",
    "CANCELED": "skipped",
    "USER_CANCELED": "skipped",
    "UPSTREAM_CANCELED": "skipped",
    "DISABLED": "skipped",
    "UPSTREAM_FAILED": "upstream_failed",
    "TIMEDOUT": "timed_out",
}
OPEN_STATES = {"BLOCKED", "PENDING", "QUEUED", "RUNNING", "TERMINATING", "WAITING", "WAITING_FOR_RETRY"}


class SnowflakeResources(Resources):
    schemas: list[SchemaPath] = Field(min_length=1, max_length=50)


class DatabricksResources(Resources):
    jobs: list[int] = Field(min_length=1, max_length=50)
    tables: list[TablePath] = Field(default_factory=list, max_length=100)
    repository: str = Field(default="", max_length=200)


class Snowflake(Connector):
    provider = "snowflake"
    versions = ("v2",)
    resources = SnowflakeResources

    def parts(self) -> list[Part]:
        return [
            Part("tasks", ("lineage_edge", "asset_catalog", "deployment_event"), self.tasks),
            Part("tables", ("asset_catalog",), self.tables),
        ]

    @staticmethod
    def after(operation: Operation) -> Any:
        def following(reply: Reply, _: Row) -> Row | None:
            rows = items_of(reply.data, None, operation)
            return {"fromName": rows[-1]["name"]} if len(rows) >= LISTED else None

        return following

    def tasks(self) -> None:
        self.note(
            "run history is not read, because Snowflake serves it only through a running warehouse;"
            " add an authorised export of TASK_HISTORY or QUERY_HISTORY to the project folder"
        )
        for path in self.asked.schemas:
            self.attempt(f"tasks of {path}", self.tasks_of, path)

    def tasks_of(self, path: str) -> None:
        database, _, schema = path.partition(".")
        place = {"database": database, "schema": schema}
        for reply in self.client.pages(SNOW_TASKS, self.after(SNOW_TASKS), place, {"showLimit": LISTED}):
            for row in items_of(reply.data, None, SNOW_TASKS):
                name = str(row["name"])
                where = Place("tasks", path, name, "", str(row.get("last_committed_on") or "") or None)

                def fill(into: Collected, row: Row = row, name: str = name) -> None:
                    into.asset(name, "task")
                    for before in row.get("predecessors") or []:
                        into.edge(str(before).split(".")[-1].strip('"'), name, "control", None)
                    self.changes(path, name, row, into)

                self.convert(where, reply, fill)

    def changes(self, path: str, name: str, row: Row, into: Collected) -> None:
        base = {"target": name, "kind": "config", "files": [], "resource": f"{path}.{name}"}
        suspended = timestamp(row.get("last_suspended_on"))
        if str(row.get("state") or "").lower() == "suspended" and self.window.holds(suspended):
            into.deployments.append(
                base
                | {
                    "deploy_id": f"{name}:suspended:{suspended}",
                    "deployed_at": suspended,
                    "setting": "state",
                    "previous_value": "started",
                    "new_value": "suspended",
                    "summary": f"task {name} was suspended",
                }
            )
        committed = timestamp(row.get("last_committed_on"))
        if self.window.holds(committed):
            into.deployments.append(
                base
                | {
                    "deploy_id": f"{name}:committed:{committed}",
                    "deployed_at": committed,
                    "kind": "deployment",
                    "summary": f"a new version of task {name} was committed",
                }
            )

    def tables(self) -> None:
        for path in self.asked.schemas:
            self.attempt(f"tables of {path}", self.tables_of, path)
        self.note(
            "Snowflake does not date table definitions, so its columns are not used as earlier evidence"
        )

    def tables_of(self, path: str) -> None:
        database, _, schema = path.partition(".")
        place = {"database": database, "schema": schema}
        for reply in self.client.pages(SNOW_TABLES, self.after(SNOW_TABLES), place, {"showLimit": LISTED}):
            for row in items_of(reply.data, None, SNOW_TABLES):
                name = str(row["name"])
                created = timestamp(row.get("created_on"))
                if created and created > iso(self.window.end):
                    continue
                asset = {"name": f"{schema}.{name}", "type": "table", "owner": row.get("owner")}
                self.add("asset_catalog", asset, Place("tables", path, name), reply)


class Databricks(Connector):
    provider = "databricks"
    versions = ("2.2",)
    resources = DatabricksResources

    def parts(self) -> list[Part]:
        self.failed: list[tuple[str, str, int, str]] = []
        found = [
            Part("job runs", ("task_run", "lineage_edge", "asset_catalog"), self.runs),
            Part("run errors", ("service_log",), self.errors, after="job runs"),
        ]
        if self.asked.tables:
            found.append(Part("table definitions", ("schema_snapshot", "asset_catalog"), self.tables))
        return found

    def runs(self) -> None:
        self.note("table lineage is served only through SQL, so only dependencies between job tasks are read")
        for job in self.asked.jobs:
            self.attempt(f"runs of job {job}", self.runs_of, job)

    def runs_of(self, job: int) -> None:
        def following(reply: Reply, _: Row) -> Row | None:
            token = reply.data.get("next_page_token") if isinstance(reply.data, dict) else None
            return {"page_token": str(token)} if token else None

        params = {
            "job_id": job,
            "start_time_from": millis(self.window.start),
            "start_time_to": millis(self.window.end),
            "expand_tasks": "true",
            "limit": 25,
        }
        for reply in self.client.pages(JOB_RUNS, following, params=params):
            for run in items_of(reply.data, "runs", JOB_RUNS):
                if int(run.get("job_id") or 0) != job:
                    continue
                if run.get("has_more"):
                    self.note(f"run {run['run_id']} of job {job} has more tasks than were listed")
                for task in run.get("tasks") or [run]:
                    self.one_task(job, run, task, reply)

    @staticmethod
    def status_of(task: Row) -> tuple[str, str | None]:
        state, status = task.get("state") or {}, task.get("status") or {}
        ending = status.get("termination_details") or {}
        life = str(status.get("state") or state.get("life_cycle_state") or "").upper()
        if life in OPEN_STATES:
            return "running", None
        said = str(state.get("result_state") or ending.get("code") or life).upper()
        return RESULTS.get(said, "failed"), ending.get("message") or state.get("state_message")

    def one_task(self, job: int, run: Row, task: Row, reply: Reply) -> None:
        name = str(task.get("task_key") or run.get("run_name") or f"job-{job}")
        pipeline = str(run.get("run_name") or f"job-{job}")
        status, message = self.status_of(task)
        attempt = int(task.get("attempt_number") or 0) + 1
        mark, task_run = str(run["run_id"]), str(task["run_id"])
        git = task.get("git_source") or run.get("git_source") or {}
        revision = (git.get("git_snapshot") or {}).get("used_commit") or git.get("git_commit")
        file = (task.get("spark_python_task") or {}).get("python_file")

        def fill(into: Collected) -> None:
            into.asset(name, "task")
            into.asset(pipeline, "pipeline")
            for before in task.get("depends_on") or []:
                into.edge(str(before["task_key"]), name, "control", None)
            made: Row = {
                "run_id": mark,
                "pipeline": pipeline,
                "batch": timestamp(run.get("start_time")),
                "task": name,
                "status": status,
                "attempt": attempt,
                "started_at": timestamp(task.get("start_time") or run.get("start_time")),
                "ended_at": timestamp(task.get("end_time") or None),
                "error": message if status in {"failed", "timed_out"} else None,
                "warehouse_job_id": None,
            }
            if revision:
                made["code_revision"] = str(revision)
            if revision and file and self.asked.repository and not str(file).startswith(("/", "dbfs:")):
                made["code_file"] = {"repo": self.asked.repository, "path": str(file)}
            into.runs.append(made)

        url = self.link(f"/#job/{job}/run/{task_run}")
        place = Place("jobs/runs", f"{job}/{name}", task_run, url, str(revision) if revision else None)
        self.convert(place, reply, fill)
        if status == "failed":
            self.failed.append((task_run, name, attempt, url))

    def errors(self) -> None:
        latest = list(reversed(self.failed[-self.source.limits.files :])) if self.source.limits.files else []
        for task_run, name, attempt, url in latest:
            self.attempt(f"error of run {task_run}", self.error, task_run, name, attempt, url)

    def error(self, task_run: str, name: str, attempt: int, url: str) -> None:
        reply = self.client.read(RUN_OUTPUT, params={"run_id": task_run})
        told = reply.data if isinstance(reply.data, dict) else {}
        said = str(told.get("error") or "")
        ended = timestamp((told.get("metadata") or {}).get("end_time") or None)
        if not said or not ended:
            return
        self.note("the results that runs returned were not kept, only their error messages")
        line = {
            "ts": ended,
            "service": name,
            "status": None,
            "severity": "ERROR",
            "message": said[:8000],
            "request_id": f"{task_run}:error",
            "attempt": attempt,
            "latency_ms": None,
        }
        self.add("service_log", line, Place("jobs/runs/get-output", name, task_run, url), reply)

    def tables(self) -> None:
        for table in self.asked.tables:
            self.attempt(f"definition of {table}", self.table, table)

    def table(self, name: str) -> None:
        reply = self.client.read(CATALOG_TABLE, {"table": name})
        row = reply.data if isinstance(reply.data, dict) else {}
        changed = timestamp(row.get("updated_at") or row.get("created_at"))
        place = Place("unity-catalog/tables", name, str(row.get("table_id") or name), "", changed)
        kind = "view" if "VIEW" in str(row.get("table_type")) else "table"
        self.add("asset_catalog", {"name": name, "type": kind, "owner": row.get("owner")}, place, reply)
        if changed is None or changed > iso(self.window.end):
            self.note(f"{name} changed after the alert, so its columns at that time are not known")
            return
        columns = [
            {
                "name": c["name"],
                "type": c.get("type_text"),
                "mode": "REQUIRED" if c.get("nullable") is False else "NULLABLE",
            }
            for c in row.get("columns") or []
        ]
        shape = {"table": name, "captured_at": changed, "version": changed, "columns": columns}
        self.add("schema_snapshot", shape, place, reply)
