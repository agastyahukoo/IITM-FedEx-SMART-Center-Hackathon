import json
import shutil
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DAY = "2026-11-03"
HOURS = ["09", "10", "11", "12", "13", "14"]
SVC, RAW, LOAD, CALLS, SHAPE, MART = (
    "ferro-dock-api",
    "ferro_raw_calls",
    "ferro_load_calls",
    "ferro_calls",
    "ferro_shape_calls",
    "ferro_call_mart",
)
REF, BOARD, EXPORT, PIPE = "ferro_ref_berths", "ferro-call-board", "ferro-call-export", "ferro_calls_flow"
TARIFF_SRC, TARIFF_TASK, TARIFF = "ferro_tariff_src", "ferro_sync_tariffs", "ferro_tariffs"
REPO, QUERY = "ferro-sql", "sql/shape_calls.sql"
Files = dict[str, Any]


def ts(hour: str, minute: str = "00", second: str = "00") -> str:
    return f"{DAY}T{hour}:{minute}:{second}Z"


SHAPE_SQL = [
    "-- shape berth calls for the mart",
    "SELECT",
    "  c.call_id,",
    "  c.vessel_ref,",
    "  c.arrived_at,",
    "  c.departed_at,",
    "  r.berth_name,",
    "  TIMESTAMP_DIFF(c.departed_at, c.arrived_at, MINUTE) AS dwell_minutes,",
    "  c.berth_code",
    "FROM ferro_calls AS c",
    "JOIN ferro_ref_berths AS r ON r.berth_code = c.berth_code",
]
CALL_COLUMNS = ["call_id", "vessel_ref", "arrived_at", "departed_at", "berth_code"]


def base(failing: str) -> Files:
    runs, jobs = [], []
    for hour in HOURS:
        batch = ts(hour)
        for task, offset in ((LOAD, "01"), (SHAPE, "06")):
            job = f"fjob-{hour}00-{task.split('_')[1]}"
            status = "success"
            upstream: list[str] = []
            if hour == "14" and failing == LOAD and task == SHAPE:
                status, upstream = "skipped", [LOAD]
            if hour == "14" and task == failing:
                status = "failed"
            run = {
                "run_id": f"r-{hour}00",
                "pipeline": PIPE,
                "batch": batch,
                "task": task,
                "status": status,
                "attempt": 1,
                "started_at": ts(hour, offset, "10"),
                "ended_at": ts(hour, offset, "50") if status != "skipped" else ts(hour, offset, "10"),
                "warehouse_job_id": job if status != "skipped" else None,
                "upstream_failed": upstream,
                "environment": "production",
                "region": "eu",
                "backfill": False,
            }
            if task == SHAPE:
                run["code_revision"] = "rev-fs-12"
            runs.append(run)
            if status == "skipped":
                continue
            entry: dict[str, Any] = {
                "job_id": job,
                "task": task,
                "state": "FAILED" if status == "failed" else "DONE",
                "created_at": ts(hour, offset, "12"),
                "ended_at": ts(hour, offset, "48"),
                "error": None,
                "referenced_tables": [RAW] if task == LOAD else [CALLS, REF],
            }
            if task == SHAPE:
                entry["query_file"] = {"repo": REPO, "path": QUERY, "revision": "rev-fs-12"}
            jobs.append(entry)
        runs.append(
            {
                "run_id": f"t-{hour}00",
                "pipeline": "ferro_tariff_flow",
                "batch": batch,
                "task": TARIFF_TASK,
                "status": "success",
                "attempt": 1,
                "started_at": ts(hour, "20"),
                "ended_at": ts(hour, "21"),
                "warehouse_job_id": None,
                "upstream_failed": [],
                "environment": "production",
                "region": "eu",
                "backfill": False,
            }
        )

    def edge(a: str, b: str, kind: str = "data") -> dict[str, Any]:
        return {"from": a, "to": b, "kind": kind, "verified": True, "observed_at": ts("08")}

    return {
        "manifest.json": {
            "schema": "tracer-bundle/1",
            "scenario_id": "",
            "environment": "production",
            "project": "ferro-port",
            "data_cutoff": ts("14", "40"),
            "primary_alert": "fa-1",
        },
        "alerts.json": {
            "alerts": [
                {
                    "alert_id": "fa-1",
                    "source_event_id": "",
                    "fired_at": ts("14", "09"),
                    "rule": "task_failed",
                    "resource": {"name": failing, "type": "task"},
                    "environment": "production",
                    "message": f"{failing} failed for the 14:00 batch",
                }
            ]
        },
        "catalog.json": {
            "assets": [
                {"name": SVC, "type": "service", "criticality": "high", "owner": "team-dock"},
                {"name": RAW, "type": "table", "criticality": "medium", "owner": "team-dock"},
                {"name": LOAD, "type": "task", "criticality": "high", "owner": "team-port-data"},
                {"name": CALLS, "type": "table", "criticality": "high", "owner": "team-port-data"},
                {"name": REF, "type": "table", "criticality": "medium", "owner": "team-port-data"},
                {"name": SHAPE, "type": "task", "criticality": "high", "owner": "team-port-data"},
                {"name": MART, "type": "table", "criticality": "high", "owner": "team-port-data"},
                {"name": BOARD, "type": "dashboard", "criticality": "critical", "owner": "team-harbour-ops"},
                {"name": EXPORT, "type": "extract", "criticality": "high", "owner": "team-finance"},
                {"name": TARIFF_SRC, "type": "table", "criticality": "low", "owner": "team-finance"},
                {"name": TARIFF_TASK, "type": "task", "criticality": "low", "owner": "team-finance"},
                {"name": TARIFF, "type": "table", "criticality": "low", "owner": "team-finance"},
            ]
        },
        "lineage.json": {
            "edges": [
                edge(SVC, RAW),
                edge(RAW, LOAD),
                edge(LOAD, CALLS),
                edge(CALLS, SHAPE),
                edge(REF, SHAPE),
                edge(SHAPE, MART),
                edge(MART, BOARD),
                edge(MART, EXPORT),
                edge(TARIFF_SRC, TARIFF_TASK),
                edge(TARIFF_TASK, TARIFF),
            ]
        },
        "pipeline_runs.json": {"runs": runs},
        "warehouse_jobs.json": {"jobs": jobs},
        "consumers.json": {
            "consumers": [
                {
                    "asset": BOARD,
                    "type": "dashboard",
                    "schedule": "hourly at :30",
                    "next_due": ts("14", "55"),
                    "last_run_status": "success",
                    "last_run_at": ts("13", "30"),
                },
                {
                    "asset": EXPORT,
                    "type": "extract",
                    "schedule": "daily 18:00 UTC",
                    "next_due": f"{DAY}T18:00:00Z",
                    "last_run_status": "success",
                    "last_run_at": "2026-11-02T18:00:00Z",
                },
            ]
        },
        "deployments.json": {"deployments": []},
    }


def run_of(files: Files, task: str, hour: str = "14") -> dict[str, Any]:
    return next(
        r for r in files["pipeline_runs.json"]["runs"] if r["task"] == task and r["batch"] == ts(hour)
    )


def job_of(files: Files, task: str, hour: str = "14") -> dict[str, Any]:
    return next(
        j
        for j in files["warehouse_jobs.json"]["jobs"]
        if j["task"] == task and j["created_at"].startswith(f"{DAY}T{hour}")
    )


def fail(files: Files, task: str, error: str, job_error: dict[str, Any] | None = None) -> None:
    run_of(files, task)["error"] = error
    if job_error is not None:
        job_of(files, task)["error"] = job_error


def deploy(bundle: Files, **record: Any) -> None:
    bundle["deployments.json"]["deployments"].append(record)


def manifests(
    files: Files,
    asset: str,
    arrived: dict[str, int],
    expected: int = 12,
    duplicates: dict[str, int] | None = None,
) -> None:
    rows = files.setdefault("batch_manifests.json", {"manifests": []})["manifests"]
    for hour in HOURS:
        got = arrived.get(hour, expected)
        row = {
            "manifest_id": f"mf-{asset}-{hour}",
            "asset": asset,
            "batch": ts(hour),
            "sealed_at": ts(hour, "00", "40"),
            "partitions_expected": expected,
            "partitions_arrived": got,
            "count_check": "passed" if got >= expected else "failed",
            "producer_revision": "v5.2.0",
            "run_id": f"r-{hour}00",
        }
        if duplicates is not None:
            row["duplicate_keys"] = duplicates.get(hour, 0)
        rows.append(row)


def snapshots(files: Files, before: list[str], after: list[str]) -> None:
    files["schema_snapshots.json"] = {
        "snapshots": [
            {
                "table": CALLS,
                "captured_at": ts("13", "00", "30"),
                "version": "v5.2.0",
                "columns": [{"name": c, "type": "STRING"} for c in before],
            },
            {
                "table": CALLS,
                "captured_at": ts("14", "00", "30"),
                "version": "v5.3.0",
                "columns": [{"name": c, "type": "STRING"} for c in after],
            },
        ]
    }


def repo(files: Files, revision: str, lines: list[str]) -> None:
    files[f"repo/{REPO}/{revision}/{QUERY}"] = "\n".join(lines) + "\n"


def attempts(files: Files, statuses: list[int]) -> None:
    files["api_attempts.jsonl"] = [
        {
            "ts": ts("14", f"{2 + 3 * n:02d}", "10"),
            "service": SVC,
            "batch": "14:00",
            "status": status,
            "attempt": n + 1,
            "message": "ok" if status < 400 else "dock api throttled the request",
            "request_id": f"fq-{n}",
        }
        for n, status in enumerate(statuses)
    ]


Case = Callable[[], tuple[Files, dict[str, Any]]]
CASES: dict[str, Case] = {}


def case(name: str) -> Callable[[Case], Case]:
    def register(fn: Case) -> Case:
        CASES[name] = fn
        return fn

    return register


def expect(
    domain: str,
    kind: str,
    failing: str,
    mechanisms: list[str],
    grades: list[str],
    statuses: list[str],
    **more: Any,
) -> dict[str, Any]:
    return {
        "domain": domain,
        "kind": kind,
        "origin": "newly_authored",
        "verdict": more.pop("verdict", "REAL"),
        "first_failing_component": failing,
        "mechanisms": mechanisms,
        "grades": grades,
        "recommendation_status": statuses,
        "forbidden_text": more.pop("forbidden_text", []),
        "required_text": more.pop("required_text", []),
        "no_initiating_change": more.pop("no_initiating_change", False),
        **more,
    }


PROPOSED, WITHHELD, NONE = "proposed_not_applied", "withheld_pending_evidence", "none"
ABSTAIN = [WITHHELD, NONE]


@case("dp_confirmed")
def dp_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "load aborted: input batch for ferro_raw_calls is incomplete (6 of 12 partitions sealed)")
    manifests(f, RAW, {"14": 6})
    return f, expect(
        "pipelines",
        "confirmed",
        LOAD,
        ["upstream_input_never_completed"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
    )


@case("dp_alternative")
def dp_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "Out of memory: loader container killed at the 1Gi limit")
    manifests(f, RAW, {"13": 9})
    deploy(
        f,
        deploy_id="fd-77",
        target=PIPE,
        kind="config",
        revision="cfg-41",
        previous_revision="cfg-40",
        deployed_at=ts("13", "30"),
        setting="loader_memory_limit",
        previous_value="4Gi",
        new_value="1Gi",
        summary="right-size loader",
    )
    return f, expect(
        "pipelines",
        "alternative",
        LOAD,
        ["configuration_regression"],
        ["Medium", "High"],
        [PROPOSED],
        forbidden_text=["partition"],
        required_text=["4Gi"],
    )


@case("dp_insufficient")
def dp_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    del f["deployments.json"]
    return f, expect("pipelines", "insufficient", LOAD, ["none"], ["Low"], ABSTAIN, no_initiating_change=True)


@case("sc_confirmed")
def sc_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "query failed",
        {
            "reason": "invalidQuery",
            "message": "Unrecognized name: berth_code at [9:3]",
            "line": 9,
            "column": 3,
            "field": "berth_code",
        },
    )
    snapshots(f, CALL_COLUMNS, ["call_id", "vessel_ref", "arrived_at", "departed_at", "berth_id"])
    repo(f, "rev-fs-12", SHAPE_SQL)
    deploy(
        f,
        deploy_id="fd-81",
        target=SVC,
        kind="producer",
        revision="v5.3.0",
        previous_revision="v5.2.0",
        deployed_at=ts("13", "40"),
        summary="emit berth_id instead of berth_code",
    )
    deploy(
        f,
        deploy_id="fd-12",
        target=PIPE,
        kind="reader",
        repo=REPO,
        revision="rev-fs-12",
        deployed_at="2026-11-01T09:00:00Z",
        files=[QUERY],
        summary="reader release",
    )
    return f, expect(
        "data_contracts",
        "confirmed",
        SHAPE,
        ["field_changed_at_source_reader_unchanged"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
        required_text=["berth_code"],
    )


@case("sc_alternative")
def sc_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "query failed",
        {
            "reason": "invalidQuery",
            "message": "Unrecognized name: berth_cdoe at [9:3]",
            "line": 9,
            "column": 3,
            "field": "berth_cdoe",
        },
    )
    snapshots(f, CALL_COLUMNS, CALL_COLUMNS)
    changed = [*SHAPE_SQL[:8], "  c.berth_cdoe", *SHAPE_SQL[9:]]
    repo(f, "rev-fs-12", SHAPE_SQL)
    repo(f, "rev-fs-13", changed)
    run_of(f, SHAPE)["code_revision"] = "rev-fs-13"
    job_of(f, SHAPE)["query_file"]["revision"] = "rev-fs-13"
    deploy(
        f,
        deploy_id="fd-13",
        target=PIPE,
        kind="reader",
        repo=REPO,
        revision="rev-fs-13",
        previous_revision="rev-fs-12",
        deployed_at=ts("13", "45"),
        files=[QUERY],
        summary="tidy shape query",
    )
    deploy(
        f,
        deploy_id="fd-82",
        target=SVC,
        kind="producer",
        revision="v5.2.1",
        previous_revision="v5.2.0",
        deployed_at=ts("13", "50"),
        summary="documentation only",
    )
    return f, expect(
        "data_contracts",
        "alternative",
        SHAPE,
        ["reader_references_absent_name"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
        forbidden_text=["fd-82", "v5.2.1"],
    )


@case("sc_insufficient")
def sc_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "query failed",
        {
            "reason": "invalidQuery",
            "message": "Unrecognized name: berth_code at [9:3]",
            "line": 9,
            "column": 3,
            "field": "berth_code",
        },
    )
    del f["deployments.json"]
    return f, expect(
        "data_contracts",
        "insufficient",
        SHAPE,
        [
            "none",
            "field_changed_at_source_reader_unchanged",
            "expression_or_join_defect",
            "reader_references_absent_name",
        ],
        ["Low"],
        ABSTAIN,
        no_initiating_change=True,
    )


@case("sq_confirmed")
def sq_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "MERGE failed",
        {
            "reason": "invalidQuery",
            "message": "UPDATE/MERGE must match at most one source row for each target row",
        },
    )
    manifests(f, CALLS, {}, duplicates={"14": 37})
    return f, expect(
        "sql_transformations",
        "confirmed",
        SHAPE,
        ["duplicate_keys_upstream"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
    )


@case("sq_alternative")
def sq_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "query failed",
        {
            "reason": "resourcesExceeded",
            "message": "Resources exceeded during query execution: The query could not be executed in the allotted memory.",
        },
    )
    manifests(f, CALLS, {}, duplicates={})
    return f, expect(
        "sql_transformations",
        "alternative",
        SHAPE,
        ["resource_limit_reached"],
        ["Low", "Medium", "High"],
        [PROPOSED, WITHHELD],
        forbidden_text=["duplicate"],
    )


@case("sq_insufficient")
def sq_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "query failed",
        {"reason": "invalidQuery", "message": "Syntax error: Unexpected keyword WHERE at [12:1]"},
    )
    del f["deployments.json"]
    return f, expect(
        "sql_transformations",
        "insufficient",
        SHAPE,
        ["none", "expression_or_join_defect", "reader_references_absent_name"],
        ["Low"],
        ABSTAIN,
        no_initiating_change=True,
    )


@case("gc_confirmed")
def gc_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "503 Service Unavailable: ferro-dock-api backend unavailable")
    f["service_health.json"] = {
        "events": [
            {
                "event_id": "fh-310",
                "service": SVC,
                "region": "eu",
                "started_at": ts("13", "55"),
                "ended_at": None,
                "summary": "elevated errors in eu",
            }
        ]
    }
    return f, expect(
        "gcp",
        "confirmed",
        LOAD,
        ["provider_incident"],
        ["Medium", "High"],
        [PROPOSED],
        required_text=["fh-310"],
    )


@case("gc_alternative")
def gc_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "429 Quota exceeded for quota metric 'requests_per_minute' of service ferro-dock-api")
    f["service_health.json"] = {
        "events": [
            {
                "event_id": "fh-311",
                "service": SVC,
                "region": "us-central1",
                "started_at": ts("13", "55"),
                "ended_at": None,
                "summary": "us-central1 only",
            }
        ]
    }
    f["quota.json"] = {
        "quotas": [
            {
                "service": SVC,
                "metric": "requests_per_minute",
                "limit": 600,
                "usage": 600,
                "sampled_at": ts("14", "01"),
            }
        ]
    }
    return f, expect(
        "gcp",
        "alternative",
        LOAD,
        ["local_quota_limit"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
        forbidden_text=["fh-311"],
    )


@case("gc_insufficient")
def gc_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "503 Service Unavailable: backend unavailable")
    f["service_health.json"] = {"events": []}
    return f, expect(
        "gcp",
        "insufficient",
        LOAD,
        ["none", "provider_incident"],
        ["Low"],
        ABSTAIN,
        no_initiating_change=True,
    )


@case("au_confirmed")
def au_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(
        f, LOAD, "Access Denied: Table ferro_raw_calls: User does not have permission bigquery.tables.getData"
    )
    for r in f["pipeline_runs.json"]["runs"]:
        if r["task"] == LOAD:
            r["service_account"] = "sa-ferro-loader"
    deploy(
        f,
        deploy_id="fd-90",
        target=PIPE,
        kind="identity",
        deployed_at=ts("13", "20"),
        identity="sa-ferro-loader",
        permission="roles/bigquery.dataViewer",
        resource=RAW,
        change="removed",
        summary="least-privilege sweep",
    )
    return f, expect(
        "auth_connectivity",
        "confirmed",
        LOAD,
        ["entitlement_missing_or_revoked"],
        ["Medium", "High"],
        [PROPOSED],
        required_text=["roles/bigquery.dataViewer", "sa-ferro-loader"],
    )


@case("au_alternative")
def au_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, 'could not translate host name "ferro-db.internal" to address: Name or service not known')
    deploy(
        f,
        deploy_id="fd-91",
        target=PIPE,
        kind="identity",
        deployed_at=ts("13", "20"),
        identity="sa-ferro-reports",
        permission="roles/storage.objectViewer",
        resource="ferro_archive",
        change="added",
        summary="archive access",
    )
    return f, expect(
        "auth_connectivity",
        "alternative",
        LOAD,
        ["connection_path_broken"],
        ["Low", "Medium", "High"],
        [PROPOSED, WITHHELD],
        forbidden_text=["Restore", "sa-ferro-reports"],
    )


@case("au_insufficient")
def au_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "ERROR: permission denied for table ferro_raw_calls")
    del f["deployments.json"]
    return f, expect(
        "auth_connectivity",
        "insufficient",
        LOAD,
        ["entitlement_missing_or_revoked", "none"],
        ["Low", "Medium"],
        ABSTAIN,
        no_initiating_change=True,
        forbidden_text=["Restore"],
    )


@case("if_confirmed")
def if_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(f, SHAPE, "Out of memory: shape worker killed at the 1Gi limit")
    deploy(
        f,
        deploy_id="fd-60",
        target=PIPE,
        kind="config",
        revision="cfg-51",
        previous_revision="cfg-50",
        deployed_at=ts("13", "30"),
        setting="shape_worker_memory",
        previous_value="4Gi",
        new_value="1Gi",
        summary="right-size shape workers",
    )
    return f, expect(
        "infra_config",
        "confirmed",
        SHAPE,
        ["configuration_regression"],
        ["Medium", "High"],
        [PROPOSED],
        required_text=["shape_worker_memory", "4Gi"],
    )


@case("if_alternative")
def if_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        "Traceback (most recent call last):\n  File \"ferro/shape.py\", line 88, in shape\n    frame = frame.append(extra)\nAttributeError: 'DataFrame' object has no attribute 'append'",
    )
    deploy(
        f,
        deploy_id="fd-61",
        target=PIPE,
        kind="config",
        revision="cfg-52",
        previous_revision="cfg-51",
        deployed_at=ts("13", "30"),
        setting="log_line_format",
        previous_value="text",
        new_value="json",
        summary="structured logs",
    )
    deploy(
        f,
        deploy_id="fd-62",
        target=PIPE,
        kind="dependency",
        revision="pandas-2.0.0",
        previous_revision="pandas-1.5.3",
        deployed_at=ts("13", "35"),
        summary="upgrade pandas to 2.0.0",
    )
    return f, expect(
        "infra_config",
        "alternative",
        SHAPE,
        ["runtime_or_code_defect"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
        forbidden_text=["log_line_format"],
    )


@case("if_insufficient")
def if_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(f, SHAPE, "worker lost: heartbeat timed out")
    deploy(
        f,
        deploy_id="fd-63",
        target=PIPE,
        kind="config",
        revision="cfg-53",
        previous_revision="cfg-52",
        deployed_at=ts("13", "30"),
        setting="retry_backoff",
        previous_value="5s",
        new_value="30s",
        summary="slower retries",
    )
    return f, expect(
        "infra_config",
        "insufficient",
        SHAPE,
        ["none"],
        ["Low"],
        ABSTAIN,
        no_initiating_change=True,
        forbidden_text=["retry_backoff back"],
    )


@case("ap_confirmed")
def ap_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "load gave up: dock api kept refusing requests")
    manifests(f, RAW, {"14": 8})
    attempts(f, [429, 503, 429, 503])
    return f, expect(
        "api_dependencies",
        "confirmed",
        LOAD,
        ["source_unavailable_or_incomplete"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
    )


@case("ap_alternative")
def ap_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "load gave up: dock api throttled the request")
    retry = dict(
        run_of(f, LOAD),
        attempt=2,
        status="success",
        started_at=ts("14", "20", "10"),
        ended_at=ts("14", "21", "40"),
        warehouse_job_id=None,
    )
    retry.pop("error", None)
    f["pipeline_runs.json"]["runs"].append(retry)
    attempts(f, [429, 429, 200])
    return f, expect(
        "api_dependencies",
        "alternative",
        LOAD,
        ["source_unavailable_then_recovered", "none"],
        ["Low", "Medium", "High"],
        ABSTAIN + [PROPOSED],
        verdict="RECOVERED",
    )


@case("ap_insufficient")
def ap_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "HTTP 429 Too Many Requests from ferro-dock-api")
    del f["deployments.json"]
    return f, expect(
        "api_dependencies",
        "insufficient",
        LOAD,
        ["none", "source_unavailable_or_incomplete"],
        ["Low"],
        ABSTAIN,
        no_initiating_change=True,
    )


@case("dq_confirmed")
def dq_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "row count check failed: 31M rows against about 12M expected")
    manifests(f, RAW, {"14": 31}, expected=12)
    for row in f["batch_manifests.json"]["manifests"]:
        row["partitions_expected"] = row["partitions_arrived"]
        row["count_check"] = "passed"
    return f, expect(
        "data_quality", "confirmed", LOAD, ["abnormal_source_data"], ["Medium", "High"], [PROPOSED, WITHHELD]
    )


@case("dq_alternative")
def dq_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "row count check failed: 31M rows against about 12M expected")
    manifests(f, RAW, {}, expected=12)
    return f, expect(
        "data_quality",
        "alternative",
        LOAD,
        ["none", "downstream_step_failed_after_upstream_success"],
        ["Low", "Medium"],
        ABSTAIN,
        forbidden_text=["abnormal_source_data"],
    )


@case("dq_insufficient")
def dq_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(f, LOAD, "row count check failed")
    del f["deployments.json"]
    return f, expect(
        "data_quality", "insufficient", LOAD, ["none"], ["Low"], ABSTAIN, no_initiating_change=True
    )


@case("fw_confirmed")
def fw_confirmed() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        'Exception in thread "main" java.lang.NullPointerException: berth is null\n\tat port.ferro.Shape.dwell(Shape.java:42)\n\tat port.ferro.Shape.main(Shape.java:17)',
    )
    deploy(
        f,
        deploy_id="fd-70",
        target=PIPE,
        kind="runtime",
        revision="jdk-21.0.1",
        previous_revision="jdk-17.0.9",
        deployed_at=ts("13", "25"),
        summary="move shape workers to JDK 21",
    )
    return f, expect(
        "application_defects",
        "confirmed",
        SHAPE,
        ["runtime_or_code_defect"],
        ["Medium", "High"],
        [PROPOSED, WITHHELD],
        required_text=["jdk"],
    )


@case("fw_alternative")
def fw_alternative() -> tuple[Files, dict[str, Any]]:
    f = base(LOAD)
    fail(
        f,
        LOAD,
        'Traceback (most recent call last):\n  File "ferro/load.py", line 31, in load\n    rows = client.read(table)\ngoogle.api_core.exceptions.Forbidden: 403 Access Denied: Table ferro_raw_calls: User does not have permission bigquery.tables.getData',
    )
    for r in f["pipeline_runs.json"]["runs"]:
        if r["task"] == LOAD:
            r["identity"] = "sa-ferro-loader"
    deploy(
        f,
        deploy_id="fd-92",
        target=PIPE,
        kind="identity",
        deployed_at=ts("13", "10"),
        identity="sa-ferro-loader",
        permission="roles/bigquery.dataViewer",
        resource=RAW,
        change="revoked",
        summary="access review",
    )
    return f, expect(
        "application_defects",
        "alternative",
        LOAD,
        ["entitlement_missing_or_revoked"],
        ["Medium", "High"],
        [PROPOSED],
        forbidden_text=["code_change"],
    )


@case("fw_insufficient")
def fw_insufficient() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(
        f,
        SHAPE,
        'Traceback (most recent call last):\n  File "ferro/shape.py", line 51, in shape\n    berth = lookup[call["berth"]]\nKeyError: \'berth\'',
    )
    del f["deployments.json"]
    return f, expect(
        "application_defects",
        "insufficient",
        SHAPE,
        ["runtime_or_code_defect", "none"],
        ["Low", "Medium"],
        ABSTAIN,
        no_initiating_change=True,
    )


@case("unfamiliar_lease")
def unfamiliar_lease() -> tuple[Files, dict[str, Any]]:
    f = base(SHAPE)
    fail(f, SHAPE, "coordination lease ferro-lock-7 expired while committing the shape output")
    deploy(
        f,
        deploy_id="fd-93",
        target=TARIFF_TASK,
        kind="producer",
        revision="v1.4.0",
        previous_revision="v1.3.9",
        deployed_at=ts("13", "40"),
        summary="tariff exporter release",
    )
    return f, expect(
        "generic",
        "unfamiliar",
        SHAPE,
        ["none", "unexplained_failure"],
        ["Low"],
        ABSTAIN,
        no_initiating_change=True,
        forbidden_text=["fd-93", "v1.4.0"],
    )


@case("if_change_after_failure")
def if_change_after_failure() -> tuple[Files, dict[str, Any]]:
    f, _ = if_confirmed()
    f["deployments.json"]["deployments"][0]["deployed_at"] = ts("14", "20")
    return f, expect(
        "infra_config",
        "conflicting_time",
        SHAPE,
        ["resource_limit_reached", "none"],
        ["Low", "Medium", "High"],
        ABSTAIN,
        no_initiating_change=True,
        forbidden_text=["back to 4Gi"],
    )


@case("au_naive_timestamps")
def au_naive_timestamps() -> tuple[Files, dict[str, Any]]:
    f, e = au_confirmed()
    f["deployments.json"]["deployments"][0]["deployed_at"] = f"{DAY} 13:20:00"
    return f, {
        **e,
        "kind": "ambiguous_timestamps",
        "grades": ["Low", "Medium", "High"],
        "recommendation_status": [PROPOSED, WITHHELD],
        "required_text": [],
    }


def shuffled(name: str) -> Case:
    def build() -> tuple[Files, dict[str, Any]]:
        f, e = CASES[name]()
        for key, items in (
            ("pipeline_runs.json", "runs"),
            ("warehouse_jobs.json", "jobs"),
            ("deployments.json", "deployments"),
            ("lineage.json", "edges"),
        ):
            if key in f:
                f[key][items] = list(reversed(f[key][items]))
        f["alerts.json"]["alerts"][0]["alert_id"] = "zz-9"
        f["manifest.json"]["primary_alert"] = "zz-9"
        return f, {**e, "kind": "shuffled", "origin": f"variant_of:{name}"}

    return build


for _name in ["sc_confirmed", "au_confirmed", "if_confirmed", "gc_confirmed"]:
    CASES[f"{_name}_shuffled"] = shuffled(_name)


def write(target: Path, files: Files, name: str) -> None:
    folder = target / name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    files = deepcopy(files)
    files["manifest.json"]["scenario_id"] = name
    files["alerts.json"]["alerts"][0]["source_event_id"] = f"evt-fresh-{name}"
    for relative, content in files.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if relative.endswith(".jsonl"):
            path.write_text("".join(json.dumps(row) + "\n" for row in content))
        elif isinstance(content, str):
            path.write_text(content)
        else:
            path.write_text(json.dumps(content, indent=1) + "\n")


def main() -> None:
    target = HERE / "bundles"
    expected = {}
    for name, build in CASES.items():
        files, outcome = build()
        write(target, files, name)
        expected[name] = outcome
    (HERE / "expected.json").write_text(
        json.dumps(
            {
                "description": "Test-only expected outcomes for newly authored scenarios. Written before the first run. Never read by product code.",
                "cases": expected,
            },
            indent=1,
        )
        + "\n"
    )
    names = {
        SVC,
        RAW,
        LOAD,
        CALLS,
        SHAPE,
        MART,
        REF,
        BOARD,
        EXPORT,
        PIPE,
        TARIFF_SRC,
        TARIFF_TASK,
        TARIFF,
        REPO,
        "ferro-port",
        "sa-ferro-loader",
        "sa-ferro-reports",
        "ferro-lock-7",
        "berth_cdoe",
        "fh-310",
        "fh-311",
    }
    (HERE / "_identifiers.txt").write_text("\n".join(sorted(names)) + "\n")
    print(f"wrote {len(CASES)} bundles to {target}")


if __name__ == "__main__":
    main()
