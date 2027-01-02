import json
from typing import Any

from pydantic import Field

from tracer.common.readings import outcome, timestamp
from tracer.common.timeutil import iso
from tracer.gateway.connectors.base import Connector, Part, Place, Resources, Row, items_of
from tracer.gateway.connectors.client import Operation, Reply
from tracer.gateway.connectors.faults import NotVisible, SourceFault
from tracer.ingest.exports import dbt_manifest, dbt_name, dbt_results, is_dbt_manifest
from tracer.ingest.formats import Collected

RUNS = Operation("dbt runs", "/api/v2/accounts/{account}/runs/")
ARTIFACT = Operation("dbt artifact", "/api/v2/accounts/{account}/runs/{run}/artifacts/{name}")
PAGE = 100


class DbtResources(Resources):
    account_id: int = Field(gt=0)
    jobs: list[int] = Field(min_length=1, max_length=50)
    repository: str = Field(default="", max_length=200)
    directory: str = Field(default="", max_length=200, pattern=r"^(?:[A-Za-z0-9_\-]+/?)*$")
    runs: int = Field(default=20, ge=1, le=100)


def relation(node: Row) -> str | None:
    name = node.get("identifier") or node.get("alias") or node.get("name")
    return f"{node['schema']}.{name}" if node.get("schema") and name else None


class Dbt(Connector):
    provider = "dbt"
    versions = ("v2",)
    resources = DbtResources

    def parts(self) -> list[Part]:
        self.nodes: dict[str, Row] = {}
        self.manifest: tuple[str, Row, Reply] | None = None
        return [
            Part("dbt run results", ("task_run", "asset_catalog"), self.results),
            Part(
                "dbt dependencies",
                ("lineage_edge", "asset_catalog"),
                self.dependencies,
                after="dbt run results",
            ),
        ]

    def url(self, run: Row) -> str:
        return self.link(f"/deploy/{self.asked.account_id}/projects/{run.get('project_id')}/runs/{run['id']}")

    def listed(self) -> list[tuple[Row, Reply]]:
        def following(reply: Reply, current: Row) -> Row | None:
            reached = int(current["offset"]) + len(items_of(reply.data, "data", RUNS))
            paging = ((reply.data.get("extra") or {}).get("pagination")) or {}
            return {"offset": reached} if reached < int(paging.get("total_count") or 0) else None

        found: list[tuple[Row, Reply]] = []
        for job in self.asked.jobs:
            params = {
                "job_definition_id": job,
                "created_at__range": json.dumps([iso(self.window.start), iso(self.window.end)]),
                "order_by": "-id",
                "limit": PAGE,
                "offset": 0,
                "include_related": "job",
            }

            def of_job(job: int = job, params: Row = params) -> None:
                for reply in self.client.pages(RUNS, following, {"account": self.asked.account_id}, params):
                    for row in items_of(reply.data, "data", RUNS):
                        if int(row.get("job_definition_id") or row.get("job_id") or 0) == job:
                            found.append((row, reply))

            self.attempt(f"runs of dbt job {job}", of_job)
        return found

    def artifact(self, run: Row, name: str) -> Reply:
        place = {"account": self.asked.account_id, "run": run["id"], "name": name}
        return self.client.read(ARTIFACT, place)

    def results(self) -> None:
        runs = sorted(self.listed(), key=lambda pair: int(pair[0]["id"]), reverse=True)
        if len(runs) > self.asked.runs:
            self.note(f"results were read for the latest {self.asked.runs} of {len(runs)} dbt runs")
        for run, reply in runs[: self.asked.runs]:
            if self.manifest is None:
                self.attempt(f"manifest of run {run['id']}", self.describe, run)
            self.attempt(f"dbt run {run['id']}", self.one_run, run, reply)

    def describe(self, run: Row) -> None:
        try:
            reply = self.artifact(run, "manifest.json")
        except NotVisible:
            return
        if is_dbt_manifest(reply.data):
            self.manifest = (str(run["id"]), run, reply)
            self.nodes = {str(k): v for k, v in reply.data["nodes"].items() if isinstance(v, dict)}

    def one_run(self, run: Row, listed: Reply) -> None:
        try:
            reply = self.artifact(run, "run_results.json")
        except NotVisible:
            self.whole(run, listed)
            return
        except SourceFault:
            self.whole(run, listed)
            raise
        rows = items_of(reply.data, "results", ARTIFACT)
        metadata = reply.data.get("metadata") or {}
        revision = str(run.get("git_sha") or "") or None
        for number, row in enumerate(rows):
            unique = str(row.get("unique_id"))
            place = Place("run_results.json", unique, f"{run['id']}:{unique}", self.url(run), revision)

            def fill(into: Collected, row: Row = row, number: int = number, unique: str = unique) -> None:
                dbt_results({"metadata": metadata, "results": [row]}, "dbt", into)
                [made] = into.runs
                made.pop("ran_inside", None)
                made["run_id"] = f"{run['id']}:{number}"
                made["batch"] = timestamp(run.get("created_at"))
                self.attach_code(made, unique, revision)

            self.convert(place, reply, fill)
        if not rows:
            self.whole(run, listed)

    def attach_code(self, made: Row, unique: str, revision: str | None) -> None:
        path = (self.nodes.get(unique) or {}).get("original_file_path")
        if revision:
            made["code_revision"] = revision
        if revision and path and self.asked.repository:
            inside = "/".join(p for p in (self.asked.directory.strip("/"), str(path)) if p)
            made["code_file"] = {"repo": self.asked.repository, "path": inside.replace("\\", "/")}

    def whole(self, run: Row, reply: Reply) -> None:
        job = run.get("job") or {}
        name = str(job.get("name") or f"dbt-job-{run.get('job_definition_id')}")
        state = (
            "success"
            if run.get("is_success")
            else "failed"
            if run.get("is_error")
            else "skipped"
            if run.get("is_cancelled")
            else outcome(run.get("status_humanized")) or "running"
        )
        started = timestamp(run.get("started_at") or run.get("created_at"))

        def fill(into: Collected) -> None:
            into.asset(name, "task")
            into.runs.append(
                {
                    "run_id": str(run["id"]),
                    "pipeline": name,
                    "batch": timestamp(run.get("created_at")),
                    "task": name,
                    "status": state,
                    "attempt": 1,
                    "started_at": started,
                    "ended_at": timestamp(run.get("finished_at")),
                    "error": run.get("status_message") if state == "failed" else None,
                    **({"code_revision": str(run["git_sha"])} if run.get("git_sha") else {}),
                }
            )

        self.convert(Place("runs", name, str(run["id"]), self.url(run)), reply, fill)

    def dependencies(self) -> None:
        if self.manifest is None:
            self.note("no dbt manifest was found, so model dependencies are not known")
            return
        run_id, run, reply = self.manifest
        sources: dict[str, Any] = reply.data.get("sources") or {}
        for unique, node in self.nodes.items():
            place = Place("manifest.json", unique, f"{run_id}:{unique}", self.url(run))

            def fill(into: Collected, unique: str = unique, node: Row = node) -> None:
                task = dbt_name(unique)
                dbt_manifest({"nodes": {unique: node}}, "dbt", into)
                into.asset(task, "task")
                owner = (node.get("meta") or {}).get("owner") or node.get("group")
                into.details[task] = {"owner": owner} if owner else {}
                for parent in (node.get("depends_on") or {}).get("nodes") or []:
                    if table := relation(sources.get(str(parent)) or {}):
                        into.asset(table, "table")
                        into.edge(table, task, "data", None)
                if node.get("resource_type") in {"model", "seed", "snapshot"} and (table := relation(node)):
                    into.asset(table, "table")
                    into.edge(task, table, "data", None)

            self.convert(place, reply, fill)
