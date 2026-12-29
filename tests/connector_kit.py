import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from tracer.common.settings import ConnectorsConfig
from tracer.common.timeutil import parse_ts

Row = dict[str, Any]
CUTOFF = "2026-07-14T03:00:00Z"
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
SECRET = "held-secret-value"
GROUP = "0" * 31 + "1"
OTHER_GROUP = "0" * 31 + "2"
BOOKS = "0" * 31 + "3"


def ms(stamp: str) -> int:
    return int(parse_ts(stamp).timestamp() * 1000)


Envelope = Callable[[list[Any], int, int, int], tuple[Any, dict[str, str]]]


@dataclass
class Listing:
    rows: list[Any]
    wrap: Envelope
    start: Callable[[httpx.Request], int]
    size: int = 100
    numbered: bool = False


@dataclass
class Vendor:
    provider: str
    source: Row
    lists: dict[str, Listing]
    objects: dict[str, Any] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)
    expected: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)
    outside: tuple[str, ...] = ()
    size: int | None = None
    seen: list[httpx.Request] = field(default_factory=list)
    trouble: Callable[[httpx.Request, int], httpx.Response | None] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.trouble and (answer := self.trouble(request, len(self.seen))) is not None:
            return answer
        path = unquote(request.url.raw_path.decode().split("?")[0])
        if path in self.lists:
            found = self.lists[path]
            size = self.size or found.size
            at = found.start(request) * (size if found.numbered else 1)
            body, headers = found.wrap(found.rows[at : at + size], at, size, len(found.rows))
            return httpx.Response(200, json=body, headers=headers)
        if path in self.objects:
            return httpx.Response(200, json=self.objects[path])
        if path in self.texts:
            return httpx.Response(200, text=self.texts[path])
        return httpx.Response(404, json={"message": "not found"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def by_offset(key: str, name: str, total: Callable[[int, int, int], Row]) -> tuple[Envelope, Any]:
    def wrap(rows: list[Any], at: int, size: int, count: int) -> tuple[Any, dict[str, str]]:
        return {key: rows} | total(at, size, count), {}

    return wrap, lambda request: int(request.url.params.get(name, 0))


def by_token(key: str, name: str, reply: str, last: str = "") -> tuple[Envelope, Any]:
    def wrap(rows: list[Any], at: int, size: int, count: int) -> tuple[Any, dict[str, str]]:
        more = at + size < count
        body: Row = {key: rows}
        if more:
            body[reply] = f"t{at + size}"
        if last:
            body[last] = not more
        return body, {}

    def start(request: httpx.Request) -> int:
        given = json.loads(request.content) if request.method == "POST" else request.url.params
        return int(str(given.get(name) or "t0")[1:])

    return wrap, start


def by_page(style: str) -> tuple[Envelope, Any]:
    def wrap(rows: list[Any], at: int, size: int, count: int) -> tuple[Any, dict[str, str]]:
        following = at // size + 2
        more = at + size < count
        if style == "link":
            link = f'<https://api.github.com/x?page={following}>; rel="next"'
            return rows, {"link": link} if more else {}
        return rows, {"x-next-page": str(following) if more else ""}

    return wrap, lambda request: int(request.url.params.get("page", 1)) - 1


def instance(task: str, number: int, state: str, start: str, end: str, **more: Any) -> Row:
    return {
        "dag_id": "orders_daily",
        "dag_run_id": "scheduled__2026-07-13T02:00:00+00:00",
        "task_id": task,
        "map_index": -1,
        "logical_date": "2026-07-13T02:00:00Z",
        "start_date": start,
        "end_date": end,
        "state": state,
        "try_number": number,
        "dag_version": {"bundle_version": HEAD_SHA},
        **more,
    }


def airflow() -> Vendor:
    root = "/api/v2/dags/orders_daily"
    run = f"{root}/dagRuns/scheduled__2026-07-13T02:00:00+00:00/taskInstances/load_orders"
    first = instance("load_orders", 1, "failed", "2026-07-14T02:10:00Z", "2026-07-14T02:15:00Z")
    second = instance("load_orders", 2, "failed", "2026-07-14T02:20:00Z", "2026-07-14T02:30:00Z")
    rows = [
        instance("extract_orders", 1, "success", "2026-07-14T02:00:00Z", "2026-07-14T02:09:00Z"),
        second,
        instance("publish_orders", 1, "upstream_failed", "2026-07-14T02:30:01Z", "2026-07-14T02:30:01Z"),
        {**first, "dag_id": "payroll", "task_id": "pay_staff"},
    ]
    wrap, start = by_offset("task_instances", "offset", lambda at, size, n: {"total_entries": n})

    def log(number: int, minute: str) -> Row:
        return {
            "content": [
                {
                    "timestamp": f"2026-07-14T02:{minute}:00Z",
                    "event": "loading the partition",
                    "level": "info",
                },
                {
                    "timestamp": f"2026-07-14T02:{minute}:30Z",
                    "event": f"Task failed with exception: column amount is missing, try {number}",
                    "level": "error",
                },
            ],
            "continuation_token": None,
        }

    named = "scheduled__2026-07-13T02:00:00+00:00"
    return Vendor(
        "airflow",
        {
            "name": "airflow-prod",
            "provider": "airflow",
            "base_url": "https://airflow.example.com",
            "resources": {"dags": ["orders_daily"]},
        },
        {f"{root}/dagRuns/~/taskInstances": Listing(rows, wrap, start)},
        {
            f"{root}/tasks": {
                "tasks": [
                    {"task_id": "extract_orders", "downstream_task_ids": ["load_orders"]},
                    {"task_id": "load_orders", "downstream_task_ids": ["publish_orders"]},
                    {"task_id": "publish_orders", "downstream_task_ids": []},
                ]
            },
            f"{run}/tries": {"task_instances": [first, second], "total_entries": 2},
            f"{run}/logs/1": log(1, "14"),
            f"{run}/logs/2": log(2, "29"),
        },
        expected={
            "task_run": {
                (named, "extract_orders", "1"),
                (named, "load_orders", "1"),
                (named, "load_orders", "2"),
                (named, "publish_orders", "1"),
            },
            "lineage_edge": {("extract_orders", "load_orders"), ("load_orders", "publish_orders")},
        },
        outside=("pay_staff",),
    )


def job(name: str, created: str, ended: str, dataset: str, error: Row | None = None) -> Row:
    table = {"projectId": "acme-analytics", "datasetId": dataset}
    return {
        "jobReference": {"projectId": "acme-analytics", "jobId": name, "location": "EU"},
        "configuration": {
            "labels": {"airflow-task": "load_orders"},
            "query": {"query": "select secret_text", "destinationTable": {**table, "tableId": "orders"}},
        },
        "status": {"state": "DONE", **({"errorResult": error} if error else {})},
        "statistics": {
            "creationTime": str(ms(created)),
            "startTime": str(ms(created)),
            "endTime": str(ms(ended)),
            "query": {"referencedTables": [{**table, "tableId": "orders_raw"}]},
        },
    }


def bigquery() -> Vendor:
    root = "/bigquery/v2/projects/acme-analytics"
    dataset = f"{root}/datasets/sales"
    problem = {"reason": "invalidQuery", "message": "Unrecognized name: amount at [3:9]", "location": "query"}
    rows = [
        job("job_ok", "2026-07-13T02:20:00Z", "2026-07-13T02:21:00Z", "sales"),
        job("job_bad", "2026-07-14T02:21:00Z", "2026-07-14T02:22:00Z", "sales", problem),
        job("job_payroll", "2026-07-14T02:21:00Z", "2026-07-14T02:22:00Z", "payroll"),
    ]
    wrap, start = by_token("jobs", "pageToken", "nextPageToken")
    tables, token = by_token("tables", "pageToken", "nextPageToken")

    def table(name: str, changed: str, columns: list[str], **more: Any) -> Row:
        return {
            "tableReference": {"projectId": "acme-analytics", "datasetId": "sales", "tableId": name},
            "type": "TABLE",
            "etag": f"etag-{name}",
            "lastModifiedTime": str(ms(changed)),
            "schema": {"fields": [{"name": c, "type": "STRING"} for c in columns]},
            **more,
        }

    definition = {
        "baseTableReference": {"projectId": "acme-analytics", "datasetId": "sales", "tableId": "orders_raw"},
        "snapshotTime": "2026-07-13T00:00:00Z",
    }
    saved = table("orders_raw_0713", "2026-07-13T00:00:00Z", ["id", "amount"], type="SNAPSHOT")
    return Vendor(
        "bigquery",
        {
            "name": "bigquery-prod",
            "provider": "bigquery",
            "base_url": "https://bigquery.googleapis.com",
            "resources": {"cloud_project": "acme-analytics", "datasets": ["sales"]},
        },
        {
            f"{root}/jobs": Listing(rows, wrap, start),
            f"{dataset}/tables": Listing([saved, table("orders", CUTOFF, [])], tables, token),
        },
        {
            f"{dataset}/tables/orders_raw": table("orders_raw", "2026-07-14T01:00:00Z", ["id", "amount_usd"]),
            f"{dataset}/tables/orders": table("orders", "2026-07-14T05:00:00Z", ["id"]),
            f"{dataset}/tables/orders_raw_0713": saved | {"snapshotDefinition": definition},
        },
        expected={
            "warehouse_job": {("job_ok",), ("job_bad",)},
            "schema_snapshot": {
                ("sales.orders_raw", "2026-07-14T01:00:00Z"),
                ("sales.orders_raw", "2026-07-13T00:00:00Z"),
            },
        },
        outside=("job_payroll", "select secret_text"),
    )


def cloud_logging() -> Vendor:
    log = "projects/acme-analytics/logs/run.googleapis.com%2Fstderr"
    audit = "projects/acme-analytics/logs/cloudaudit.googleapis.com%2Factivity"
    wrap, start = by_token("entries", "pageToken", "nextPageToken")
    resource = {
        "type": "cloud_run_revision",
        "labels": {"project_id": "acme-analytics", "service_name": "orders-api"},
    }
    rows = [
        {
            "logName": log,
            "insertId": f"entry-{n}",
            "timestamp": f"2026-07-14T02:2{n}:00Z",
            "severity": "ERROR",
            "resource": resource,
            "trace": f"projects/acme-analytics/traces/{n}",
            "textPayload": f"upstream answered 503 for order {n}",
        }
        for n in (1, 2)
    ] + [
        {
            "logName": audit,
            "insertId": "audit-1",
            "timestamp": "2026-07-14T01:30:00Z",
            "severity": "NOTICE",
            "resource": resource,
            "protoPayload": {
                "methodName": "SetIamPolicy",
                "resourceName": "projects/acme-analytics/datasets/sales",
                "authenticationInfo": {"principalEmail": "someone@example.com"},
                "serviceData": {
                    "policyDelta": {
                        "bindingDeltas": [
                            {
                                "action": "REMOVE",
                                "role": "roles/bigquery.dataViewer",
                                "member": "serviceAccount:loader@acme-analytics.iam.gserviceaccount.com",
                            }
                        ]
                    }
                },
            },
        },
        {
            "logName": "projects/acme-analytics/logs/payroll",
            "insertId": "payroll-1",
            "timestamp": "2026-07-14T02:20:00Z",
            "severity": "ERROR",
            "resource": resource,
            "textPayload": "salary run",
        },
    ]
    return Vendor(
        "cloud_logging",
        {
            "name": "logging-prod",
            "provider": "cloud_logging",
            "base_url": "https://logging.googleapis.com",
            "resources": {"cloud_project": "acme-analytics", "logs": ["run.googleapis.com/stderr"]},
        },
        {"/v2/entries:list": Listing(rows, wrap, start)},
        expected={
            "service_log": {("orders-api", "entry-1", "1"), ("orders-api", "entry-2", "1")},
            "deployment_event": {("audit-1:0:0",)},
        },
        outside=("salary run", "someone@example.com"),
    )


CONFIG_PATCH = "@@ -1,2 +1,2 @@\n name: load_orders\n-batch_size: 500\n+batch_size: 5000\n"


def github() -> Vendor:
    root = "/repos/acme/analytics"
    wrap, start = by_page("link")
    deployments = [
        {"id": 2, "sha": HEAD_SHA, "created_at": "2026-07-14T01:00:00Z", "environment": "production"},
        {"id": 1, "sha": BASE_SHA, "created_at": "2026-07-01T01:00:00Z", "environment": "production"},
    ]
    commit = {
        "sha": HEAD_SHA,
        "commit": {
            "committer": {"date": "2026-07-14T00:30:00Z", "email": "someone@example.com", "name": "Someone"},
            "message": "Raise the batch size of load_orders",
        },
        "parents": [{"sha": BASE_SHA}],
    }
    return Vendor(
        "github",
        {
            "name": "github-prod",
            "provider": "github",
            "base_url": "https://api.github.com",
            "resources": {"repositories": ["acme/analytics"], "environment": "production"},
        },
        {
            f"{root}/deployments": Listing(deployments, wrap, start, numbered=True),
            f"{root}/deployments/2/statuses": Listing(
                [{"state": "success", "created_at": "2026-07-14T01:05:00Z"}], wrap, start, numbered=True
            ),
            f"{root}/deployments/1/statuses": Listing(
                [{"state": "success", "created_at": "2026-07-01T01:05:00Z"}], wrap, start, numbered=True
            ),
            f"{root}/commits": Listing([commit], wrap, start, numbered=True),
        },
        {
            f"{root}/compare/{BASE_SHA}...{HEAD_SHA}": {
                "files": [
                    {"filename": "config/load_orders.yaml", "patch": CONFIG_PATCH},
                    {
                        "filename": "sql/load_orders.sql",
                        "patch": "@@ -1 +1 @@\n-select amount\n+select amount_usd\n",
                    },
                ]
            }
        },
        {
            f"{root}/contents/sql/load_orders.sql": "select amount_usd from sales.orders_raw\n",
            f"{root}/contents/config/load_orders.yaml": "name: load_orders\nbatch_size: 5000\n",
        },
        expected={
            "deployment_event": {
                ("analytics-deploy-2",),
                (f"{HEAD_SHA}:batch_size",),
                (f"commit-{HEAD_SHA[:12]}",),
            },
            "repo_file": set(),
        },
        outside=("someone@example.com",),
    )


def gitlab() -> Vendor:
    root = "/api/v4/projects/acme/analytics"
    wrap, start = by_page("header")

    def deployment(number: int, sha: str, at: str) -> Row:
        return {
            "id": number,
            "iid": number,
            "sha": sha,
            "status": "success",
            "deployable": {"finished_at": at, "user": {"username": "someone@example.com"}},
        }

    commit = {
        "id": HEAD_SHA,
        "parent_ids": [BASE_SHA],
        "committed_date": "2026-07-14T00:30:00Z",
        "author_email": "someone@example.com",
        "message": "Raise the batch size of load_orders",
    }
    return Vendor(
        "gitlab",
        {
            "name": "gitlab-prod",
            "provider": "gitlab",
            "base_url": "https://gitlab.example.com",
            "resources": {"repositories": ["acme/analytics"], "environment": "production"},
        },
        {
            f"{root}/deployments": Listing(
                [
                    deployment(2, HEAD_SHA, "2026-07-14T01:05:00Z"),
                    deployment(1, BASE_SHA, "2026-07-01T01:05:00Z"),
                ],
                wrap,
                start,
                numbered=True,
            ),
            f"{root}/repository/commits": Listing([commit], wrap, start, numbered=True),
        },
        {
            f"{root}/repository/compare": {
                "diffs": [
                    {"new_path": "config/load_orders.yaml", "diff": CONFIG_PATCH},
                    {
                        "new_path": "sql/load_orders.sql",
                        "diff": "@@ -1 +1 @@\n-select amount\n+select amount_usd\n",
                    },
                ],
                "compare_timeout": False,
            }
        },
        {
            f"{root}/repository/files/sql/load_orders.sql/raw": "select amount_usd from sales.orders_raw\n",
            f"{root}/repository/files/config/load_orders.yaml/raw": "name: load_orders\nbatch_size: 5000\n",
        },
        expected={
            "deployment_event": {
                ("analytics-deploy-2",),
                (f"{HEAD_SHA}:batch_size",),
                (f"commit-{HEAD_SHA[:12]}",),
            },
            "repo_file": set(),
        },
        outside=("someone@example.com",),
    )


def dbt() -> Vendor:
    root = "/api/v2/accounts/77/runs"
    wrap, start = by_offset(
        "data", "offset", lambda at, size, n: {"extra": {"pagination": {"count": size, "total_count": n}}}
    )

    def run(number: int, day: str, error: bool) -> Row:
        return {
            "id": number,
            "job_definition_id": 5,
            "project_id": 9,
            "git_sha": HEAD_SHA,
            "created_at": f"2026-07-{day} 02:00:00+00:00",
            "started_at": f"2026-07-{day} 02:00:10+00:00",
            "finished_at": f"2026-07-{day} 02:05:00+00:00",
            "is_success": not error,
            "is_error": error,
            "is_cancelled": False,
            "status_message": "the build failed" if error else None,
            "job": {"name": "Nightly build"},
        }

    def results(day: str, status: str, message: str) -> Row:
        def one(unique: str, status: str, message: str, minute: str) -> Row:
            timing = [
                {
                    "started_at": f"2026-07-{day}T02:0{minute}:00Z",
                    "completed_at": f"2026-07-{day}T02:0{minute}:30Z",
                }
            ]
            return {"unique_id": unique, "status": status, "message": message, "timing": timing}

        return {
            "metadata": {"generated_at": f"2026-07-{day}T02:05:00Z", "invocation_id": f"inv-{day}"},
            "results": [
                one("model.shop.stg_orders", "success", "OK", "1"),
                one("model.shop.fct_orders", status, message, "2"),
            ],
        }

    manifest = {
        "nodes": {
            "model.shop.stg_orders": {
                "resource_type": "model",
                "schema": "sales",
                "name": "stg_orders",
                "original_file_path": "models/stg_orders.sql",
                "depends_on": {"nodes": ["source.shop.raw.orders"]},
            },
            "model.shop.fct_orders": {
                "resource_type": "model",
                "schema": "sales",
                "name": "fct_orders",
                "original_file_path": "models/fct_orders.sql",
                "depends_on": {"nodes": ["model.shop.stg_orders"]},
            },
        },
        "sources": {
            "source.shop.raw.orders": {"schema": "raw", "identifier": "orders_raw", "name": "orders"}
        },
    }
    other = run(303, "14", True) | {"job_definition_id": 6}
    return Vendor(
        "dbt",
        {
            "name": "dbt-prod",
            "provider": "dbt",
            "base_url": "https://acme.us1.dbt.com",
            "resources": {"account_id": 77, "jobs": [5], "repository": "analytics", "directory": "shop"},
        },
        {f"{root}/": Listing([run(302, "14", True), run(301, "13", False), other], wrap, start)},
        {
            f"{root}/302/artifacts/run_results.json": results(
                "14", "error", "Database Error: column amount does not exist"
            ),
            f"{root}/301/artifacts/run_results.json": results("13", "success", "OK"),
            f"{root}/302/artifacts/manifest.json": manifest,
        },
        expected={
            "task_run": {
                ("302:0", "stg_orders", "1"),
                ("302:1", "fct_orders", "1"),
                ("301:0", "stg_orders", "1"),
                ("301:1", "fct_orders", "1"),
            },
            "lineage_edge": {
                ("raw.orders", "stg_orders"),
                ("raw.orders_raw", "stg_orders"),
                ("stg_orders", "sales.stg_orders"),
                ("stg_orders", "fct_orders"),
                ("fct_orders", "sales.fct_orders"),
            },
        },
        outside=("303",),
    )


def databricks() -> Vendor:
    wrap, start = by_token("runs", "page_token", "next_page_token")

    def run(number: int, day: str, code: str, job_id: int = 11) -> Row:
        ending = {"state": "TERMINATED", "termination_details": {"code": code, "message": "Task failed"}}
        fine = {"state": "TERMINATED", "termination_details": {"code": "SUCCESS"}}
        return {
            "job_id": job_id,
            "run_id": number,
            "run_name": "Nightly orders",
            "creator_user_name": "someone@example.com",
            "start_time": ms(f"2026-07-{day}T02:00:00Z"),
            "tasks": [
                {
                    "run_id": number * 10,
                    "task_key": "ingest",
                    "attempt_number": 0,
                    "start_time": ms(f"2026-07-{day}T02:00:00Z"),
                    "end_time": ms(f"2026-07-{day}T02:05:00Z"),
                    "status": fine,
                },
                {
                    "run_id": number * 10 + 1,
                    "task_key": "match",
                    "attempt_number": 0,
                    "depends_on": [{"task_key": "ingest"}],
                    "start_time": ms(f"2026-07-{day}T02:05:00Z"),
                    "end_time": ms(f"2026-07-{day}T02:10:00Z"),
                    "status": ending,
                },
            ],
        }

    return Vendor(
        "databricks",
        {
            "name": "databricks-prod",
            "provider": "databricks",
            "base_url": "https://acme.cloud.databricks.com",
            "resources": {"jobs": [11], "tables": ["main.sales.orders"]},
        },
        {
            "/api/2.2/jobs/runs/list": Listing(
                [
                    run(2, "14", "RUN_EXECUTION_ERROR"),
                    run(1, "13", "SUCCESS"),
                    run(9, "14", "RUN_EXECUTION_ERROR", 12),
                ],
                wrap,
                start,
            )
        },
        {
            "/api/2.2/jobs/runs/get-output": {
                "error": "KeyError: amount",
                "notebook_output": {"result": "private rows"},
                "metadata": {"end_time": ms("2026-07-14T02:10:00Z")},
            },
            "/api/2.1/unity-catalog/tables/main.sales.orders": {
                "table_id": "t-1",
                "table_type": "MANAGED",
                "updated_at": ms("2026-07-14T01:00:00Z"),
                "columns": [{"name": "id", "type_text": "bigint", "nullable": False}],
            },
        },
        expected={
            "task_run": {
                ("2", "ingest", "1"),
                ("2", "match", "1"),
                ("1", "ingest", "1"),
                ("1", "match", "1"),
            },
            "service_log": {("match", "21:error", "1")},
            "lineage_edge": {("ingest", "match")},
            "schema_snapshot": {("main.sales.orders", "2026-07-14T01:00:00Z")},
        },
        outside=("private rows", "someone@example.com"),
    )


def snowflake() -> Vendor:
    root = "/api/v2/databases/SHOP/schemas/SALES"

    def listing(rows: list[Row]) -> Listing:
        def start(request: httpx.Request) -> int:
            names = [r["name"] for r in rows]
            after = request.url.params.get("fromName")
            return max(i for i, n in enumerate(names) if n == after) + 1 if after else 0

        return Listing(rows, lambda page, at, size, n: (page, {}), start)

    tasks = [
        {"name": "LOAD_ORDERS", "state": "started", "predecessors": [], "definition": "insert secret_text"},
        {
            "name": "PUBLISH_ORDERS",
            "state": "suspended",
            "predecessors": ["SHOP.SALES.LOAD_ORDERS"],
            "last_suspended_on": "2026-07-14T01:00:00Z",
        },
    ]
    tables = [
        {"name": "ORDERS", "owner": "LOADER", "created_on": "2026-01-01T00:00:00Z"},
        {"name": "ORDERS_NEW", "owner": "LOADER", "created_on": "2026-07-15T00:00:00Z"},
    ]
    return Vendor(
        "snowflake",
        {
            "name": "snowflake-prod",
            "provider": "snowflake",
            "base_url": "https://acme-shop.snowflakecomputing.com",
            "resources": {"schemas": ["SHOP.SALES"]},
        },
        {f"{root}/tasks": listing(tasks), f"{root}/tables": listing(tables)},
        expected={
            "lineage_edge": {("LOAD_ORDERS", "PUBLISH_ORDERS")},
            "deployment_event": {("PUBLISH_ORDERS:suspended:2026-07-14T01:00:00Z",)},
            "asset_catalog": {("LOAD_ORDERS",), ("PUBLISH_ORDERS",), ("SALES.ORDERS",)},
        },
        outside=("insert secret_text", "ORDERS_NEW"),
    )


def pagerduty() -> Vendor:
    wrap, start = by_offset("incidents", "offset", lambda at, size, n: {"more": at + size < n})

    def incident(name: str, status: str, service: str, created: str, resolved: str | None) -> Row:
        return {
            "id": name,
            "title": f"load_orders failed ({name})",
            "status": status,
            "created_at": created,
            "resolved_at": resolved,
            "service": {"id": service, "summary": "Orders pipeline"},
            "assignments": [{"assignee": {"summary": "someone@example.com"}}],
        }

    return Vendor(
        "pagerduty",
        {
            "name": "pagerduty-prod",
            "provider": "pagerduty",
            "base_url": "https://api.pagerduty.com",
            "web_url": "https://acme.pagerduty.com",
            "resources": {"services": ["PORDERS"]},
        },
        {
            "/incidents": Listing(
                [
                    incident("Q2", "triggered", "PORDERS", "2026-07-14T02:31:00Z", None),
                    incident("Q1", "resolved", "PORDERS", "2026-07-01T02:00:00Z", "2026-07-01T03:00:00Z"),
                    incident("Q9", "resolved", "PPAYROL", "2026-07-01T02:00:00Z", "2026-07-01T03:00:00Z"),
                ],
                wrap,
                start,
            )
        },
        expected={"past_incident": {("Q1",)}, "reference": {("Q2",)}},
        outside=("Q9", "someone@example.com"),
    )


def jira() -> Vendor:
    wrap, start = by_token("issues", "nextPageToken", "nextPageToken", "isLast")

    def issue(key: str, kind: str, closed: str | None, labels: list[str] | None = None) -> Row:
        return {
            "key": key,
            "fields": {
                "summary": f"{kind} about load_orders",
                "status": {"name": "Done" if closed else "Open"},
                "issuetype": {"name": kind},
                "labels": labels or [],
                "components": [{"name": "load_orders"}],
                "created": "2026-07-01T00:00:00.000+0000",
                "updated": closed or "2026-07-14T02:40:00.000+0000",
                "resolutiondate": closed,
            },
        }

    done = "2026-07-02T00:00:00.000+0000"
    return Vendor(
        "jira",
        {
            "name": "jira-prod",
            "provider": "jira",
            "base_url": "https://acme.atlassian.net",
            "resources": {
                "projects": ["DATA"],
                "change_types": ["Change"],
                "runbook_label": "approved-runbook",
            },
        },
        {
            "/rest/api/3/search/jql": Listing(
                [
                    issue("DATA-1", "Incident", done),
                    issue("DATA-2", "Change", done),
                    issue("DATA-3", "Task", done, ["approved-runbook"]),
                    issue("DATA-4", "Incident", None),
                    issue("HR-1", "Incident", done),
                ],
                wrap,
                start,
            )
        },
        expected={"past_incident": {("DATA-1",)}, "reference": {("DATA-2",), ("DATA-3",), ("DATA-4",)}},
        outside=("HR-1",),
    )


def servicenow() -> Vendor:
    wrap, start = by_offset("result", "sysparm_offset", lambda at, size, n: {})

    def ticket(number: str, group: str = GROUP, **more: str) -> Row:
        return {
            "sys_id": number.lower().ljust(32, "0"),
            "number": number,
            "short_description": f"{number} about load_orders",
            "assignment_group": group,
            "sys_updated_on": "2026-07-10 00:00:00",
            "cmdb_ci.name": "load_orders",
            **more,
        }

    root = "/api/now/table"
    done = {"opened_at": "2026-07-01 00:00:00", "resolved_at": "2026-07-02 00:00:00"}
    article = {
        "sys_id": "c" * 32,
        "number": "KB1",
        "short_description": "Restart the loader",
        "workflow_state": "published",
        "kb_knowledge_base": BOOKS,
        "sys_updated_on": "2026-06-01 00:00:00",
    }
    return Vendor(
        "servicenow",
        {
            "name": "servicenow-prod",
            "provider": "servicenow",
            "base_url": "https://acme.service-now.com",
            "resources": {"groups": [GROUP], "knowledge_bases": [BOOKS]},
        },
        {
            f"{root}/incident": Listing(
                [ticket("INC1", **done), ticket("INC2", opened_at="2026-07-14 02:30:00", resolved_at="")]
                + [ticket("INC9", OTHER_GROUP, **done)],
                wrap,
                start,
            ),
            f"{root}/change_request": Listing(
                [ticket("CHG1", work_start="2026-07-13 00:00:00", work_end="2026-07-13 01:00:00")],
                wrap,
                start,
            ),
            f"{root}/kb_knowledge": Listing([article], wrap, start),
        },
        expected={"past_incident": {("INC1",)}, "reference": {("INC2",), ("CHG1",), ("KB1",)}},
        outside=("INC9",),
    )


VENDORS: dict[str, Callable[[], Vendor]] = {
    "airflow": airflow,
    "bigquery": bigquery,
    "cloud_logging": cloud_logging,
    "databricks": databricks,
    "dbt": dbt,
    "github": github,
    "gitlab": gitlab,
    "jira": jira,
    "pagerduty": pagerduty,
    "servicenow": servicenow,
    "snowflake": snowflake,
}


def toml_value(value: Any) -> str:
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(k)} = {toml_value(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    return json.dumps(value)


def registry_file(folder: Path, *sources: Row, **common: Any) -> Path:
    token = folder / "token"
    token.write_text(SECRET + "\n")
    blocks = []
    for source in sources:
        row: Row = {
            "project": "orders",
            "environment": "production",
            "credential": {"kind": "token", "file": str(token)},
            **source,
            **common,
        }
        if source["provider"] == "jira":
            row["credential"] = {"kind": "basic", "username": "tracer", "file": str(token)}
        blocks.append("[[sources]]\n" + "".join(f"{k} = {toml_value(v)}\n" for k, v in row.items()))
    path = folder / "sources.toml"
    path.write_text("\n".join(blocks))
    return path


def config(folder: Path, *sources: Row, **common: Any) -> ConnectorsConfig:
    return ConnectorsConfig(registry=registry_file(folder, *sources, **common), breaker_failures=20)


def together(vendors: list[Vendor]) -> httpx.MockTransport:
    hosts = {httpx.URL(v.source["base_url"]).host: v for v in vendors}
    return httpx.MockTransport(lambda request: hosts[request.url.host](request))


def cutoff() -> datetime:
    return parse_ts(CUTOFF)
