import re
from typing import Annotated, Any
from urllib.parse import quote

from pydantic import Field

from tracer.common.levels import ERROR_LEVELS
from tracer.common.readings import timestamp
from tracer.common.timeutil import iso
from tracer.gateway.connectors.base import Connector, Part, Place, Resources, Row, items_of
from tracer.gateway.connectors.client import Operation, Reply
from tracer.gateway.connectors.faults import NotVisible
from tracer.ingest.exports import EXCEPTION
from tracer.ingest.formats import Collected, airflow, log_entries

DagId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.\-]+$", max_length=250)]
PAGE = 100
LOG_LINES = 400
TRIED = {"failed", "up_for_retry", "upstream_failed", "shutdown", "restarting"}
LEVEL = re.compile(r"\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b")


def operations(prefix: str) -> dict[str, Operation]:
    dag = f"{prefix}/dags/{{dag_id}}"
    instance = f"{dag}/dagRuns/{{run_id}}/taskInstances"
    return {
        "tasks": Operation("Airflow task list", f"{dag}/tasks"),
        "instances": Operation("Airflow task instances", instance),
        "tries": Operation("Airflow task tries", f"{instance}/{{task_id}}/tries"),
        "mapped_tries": Operation("Airflow task tries", f"{instance}/{{task_id}}/{{map_index}}/tries"),
        "log": Operation("Airflow task log", f"{instance}/{{task_id}}/logs/{{number}}"),
    }


class AirflowResources(Resources):
    dags: list[DagId] = Field(min_length=1, max_length=100)
    log_tries: int = Field(default=10, ge=0, le=50)


class Airflow(Connector):
    provider = "airflow"
    versions = ("v2", "v1")
    resources = AirflowResources

    def parts(self) -> list[Part]:
        self.calls = operations(f"/api/{self.version}")
        self.upstream: dict[tuple[str, str], list[str]] = {}
        self.tried: list[Row] = []
        return [
            Part("dependencies", ("lineage_edge", "asset_catalog"), self.dependencies),
            Part("task runs", ("task_run", "asset_catalog"), self.runs),
            Part("task logs", ("service_log",), self.logs, after="task runs"),
        ]

    def dependencies(self) -> None:
        for dag in self.asked.dags:
            self.attempt(f"dependencies of {dag}", self.tasks, dag)
        self.note("task dependencies are the ones defined now, not at the time of the alert")

    def tasks(self, dag: str) -> None:
        reply = self.client.read(self.calls["tasks"], {"dag_id": dag})
        for task in items_of(reply.data, "tasks", self.calls["tasks"]):
            name = str(task["task_id"])

            def fill(into: Collected, name: str = name, task: Row = task) -> None:
                into.asset(name, "task")
                into.asset(dag, "pipeline")
                for after in task.get("downstream_task_ids") or []:
                    into.edge(name, str(after), "control", None)

            for after in task.get("downstream_task_ids") or []:
                self.upstream.setdefault((dag, str(after)), []).append(name)
            self.convert(Place("tasks", dag, name, self.link(f"/dags/{quote(dag)}")), reply, fill)

    def runs(self) -> None:
        for dag in self.asked.dags:
            self.attempt(f"task runs of {dag}", self.instances, dag)

    def instances(self, dag: str) -> None:
        params: Row = {
            "start_date_gte": iso(self.window.start),
            "start_date_lte": iso(self.window.end),
            "limit": PAGE,
            "offset": 0,
        }
        if self.version == "v2":
            params["order_by"] = "-start_date"

        def following(reply: Reply, current: Row) -> Row | None:
            rows = items_of(reply.data, "task_instances", self.calls["instances"])
            total = reply.data.get("total_entries")
            reached = current["offset"] + len(rows)
            return {"offset": reached} if rows and reached < int(total or 0) else None

        listed: list[tuple[Row, Reply]] = []
        try:
            for reply in self.client.pages(
                self.calls["instances"], following, {"dag_id": dag, "run_id": "~"}, params
            ):
                for row in items_of(reply.data, "task_instances", self.calls["instances"]):
                    if str(row.get("dag_id")) == dag:
                        listed.append((row, reply))
        finally:
            states = {(str(r.get("dag_run_id")), str(r.get("task_id"))): r.get("state") for r, _ in listed}
            for row, reply in listed:
                self.instance(dag, row, reply, states)

    def instance(self, dag: str, row: Row, reply: Reply, states: dict[tuple[str, str], Any]) -> None:
        tries = [(row, reply)]
        if int(row.get("try_number") or 1) > 1:
            self.attempt(f"earlier tries of {row['task_id']}", lambda: tries.extend(self.earlier(dag, row)))
        for one, answer in tries:
            self.one_try(dag, {**row, **one}, answer, states)

    def earlier(self, dag: str, row: Row) -> list[tuple[Row, Reply]]:
        index = row.get("map_index")
        mapped = isinstance(index, int) and index >= 0
        place = {"dag_id": dag, "run_id": row["dag_run_id"], "task_id": row["task_id"]}
        if mapped:
            place["map_index"] = index
        call = self.calls["mapped_tries" if mapped else "tries"]
        try:
            reply = self.client.read(call, place)
        except NotVisible:
            self.note("this Airflow version does not list earlier tries, so only the last try is shown")
            return []
        latest = int(row.get("try_number") or 1)
        found = items_of(reply.data, "task_instances", call)
        return [(r, reply) for r in found if int(r.get("try_number") or 0) != latest]

    def one_try(self, dag: str, row: Row, reply: Reply, states: dict[tuple[str, str], Any]) -> None:
        run, task, number = str(row["dag_run_id"]), str(row["task_id"]), int(row.get("try_number") or 1)
        index = row.get("map_index")
        named = f"{run}#{index}" if isinstance(index, int) and index >= 0 else run
        version = row.get("dag_version") if isinstance(row.get("dag_version"), dict) else {}
        shaped = {
            "dag_id": dag,
            "task_id": task,
            "run_id": named,
            "state": row.get("state"),
            "try_number": number,
            "logical_date": row.get("logical_date") or row.get("execution_date"),
            "start_date": row.get("start_date") or row.get("queued_when"),
            "end_date": row.get("end_date"),
            **({"dag_version": version} if version else {}),
        }
        failed = [
            name
            for name in self.upstream.get((dag, task), [])
            if states.get((run, name)) in {"failed", "upstream_failed"}
        ]

        def fill(into: Collected) -> None:
            airflow([shaped], "airflow", into)
            into.runs[0]["upstream_failed"] = failed

        url = self.link(f"/dags/{quote(dag)}/runs/{quote(run, safe='')}/tasks/{quote(task)}")
        if self.version == "v1":
            url = self.link(f"/dags/{quote(dag)}/grid?dag_run_id={quote(run, safe='')}&task_id={quote(task)}")
        revision = version.get("bundle_version") if version else None
        place = Place(
            "taskInstances", f"{dag}/{task}", f"{named}:{number}", url, str(revision) if revision else None
        )
        self.convert(place, reply, fill)
        if row.get("state") in TRIED - {"upstream_failed"} and timestamp(row.get("start_date")):
            self.tried.append(row | {"named": named, "url": url, "number": number})

    def logs(self) -> None:
        latest = sorted(self.tried, key=lambda r: str(r["start_date"]), reverse=True)
        for row in latest[: self.asked.log_tries]:
            self.attempt(f"log of {row['task_id']}", self.log, row)
        if len(latest) > self.asked.log_tries:
            self.note(f"logs were read for the latest {self.asked.log_tries} of {len(latest)} failed tries")

    def log(self, row: Row) -> None:
        place: Row = {k: row[k] for k in ("dag_id", "task_id")}
        place |= {"run_id": row["dag_run_id"], "number": row["number"]}
        params: Row = {"full_content": "false"}
        if isinstance(row.get("map_index"), int) and row["map_index"] >= 0:
            params["map_index"] = row["map_index"]
        reply = self.client.read(self.calls["log"], place, params)
        entries = structured(reply.data)
        errors = [e for e in entries if e["severity"] in ERROR_LEVELS]
        kept = (
            entries
            if len(entries) <= LOG_LINES
            else [*errors[-LOG_LINES // 2 :], *entries[-LOG_LINES // 2 :]]
        )
        if len(kept) < len(entries):
            self.note(f"log of {row['task_id']}: {len(kept)} of {len(entries)} lines were kept")
        task = str(row["task_id"])
        where = Place("logs", f"{row['dag_id']}/{task}", f"{row['named']}:{row['number']}", row["url"])
        for number, entry in enumerate(kept, 1):
            line = {
                "ts": entry["ts"] or timestamp(row.get("end_date") or row["start_date"]),
                "service": task,
                "status": None,
                "severity": entry["severity"],
                "message": entry["message"],
                "request_id": f"{row['named']}:{row['number']}:{number}",
                "attempt": row["number"],
                "latency_ms": None,
            }
            self.add("service_log", line, where, reply)
        said = max((EXCEPTION.sub("", e["message"]) for e in errors), key=len, default=None)
        if said is None:
            return
        for record in self.held.records:
            fields = record.fields
            if record.source_type == "task_run" and (
                fields["run_id"],
                fields["task"],
                fields["attempt"],
            ) == (row["named"], task, row["number"]):
                fields["error"] = fields.get("error") or said[:4000]


def structured(data: Any) -> list[Row]:
    content = data.get("content") if isinstance(data, dict) else None
    if isinstance(content, str):
        return [
            {"ts": e["ts"], "severity": e["severity"], "message": e["message"]}
            for e in log_entries(content)[0]
        ]
    found: list[Row] = []
    plain: list[str] = []
    for item in content if isinstance(content, list) else []:
        if isinstance(item, dict):
            told = LEVEL.search(str(item.get("level") or "").upper())
            detail = item.get("error_detail") or item.get("exc_info")
            message = str(item.get("event") or "")
            for problem in detail if isinstance(detail, list) else []:
                if isinstance(problem, dict) and problem.get("exc_value"):
                    message += f": {problem.get('exc_type')}: {problem['exc_value']}"
            found.append(
                {
                    "ts": timestamp(item.get("timestamp")),
                    "severity": told.group(1) if told else "INFO",
                    "message": message,
                }
            )
        elif isinstance(item, str):
            plain.append(item)
    if plain:
        found += [
            {"ts": e["ts"], "severity": e["severity"], "message": e["message"]}
            for e in log_entries("\n".join(plain))[0]
        ]
    return found
