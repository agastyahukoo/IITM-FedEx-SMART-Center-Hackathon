from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from eval.generator.scenarios import Names, Scenario

DAY = "2026-12-14"


def at(hour: int, minute: int = 0, second: int = 0) -> str:
    return f"{DAY}T{hour:02d}:{minute:02d}:{second:02d}Z"


def failing_run(files: dict[str, Any], n: "Names") -> dict[str, Any]:
    return next(
        r for r in files["pipeline_runs.json"]["runs"] if r["task"] == n.stage and r["run_id"] == "sched-0900"
    )


def add_job(files: dict[str, Any], n: "Names", error: dict[str, Any]) -> None:
    job = {
        "job_id": f"{n.job_prefix}-0900-stage",
        "task": n.stage,
        "state": "FAILED",
        "created_at": at(9, 0, 25),
        "ended_at": at(9, 2),
        "error": error,
        "query_file": {"repo": n.repo, "path": n.sql_path, "revision": n.reader_rev},
        "referenced_tables": [n.source_table],
    }
    files["warehouse_jobs.json"]["jobs"].insert(0, job)


def add_deploy(files: dict[str, Any], record: dict[str, Any]) -> None:
    files["deployments.json"]["deployments"].append(record)


def manifest_of(n: "Names", manifest_id: str, batch: str, arrived: int, **extra: Any) -> dict[str, Any]:
    return {
        "manifest_id": manifest_id,
        "asset": n.source_table,
        "batch": batch,
        "sealed_at": batch,
        "partitions_expected": extra.pop("expected", arrived),
        "partitions_arrived": arrived,
        "count_check": extra.pop("count_check", "passed"),
        "producer_revision": n.old_producer_rev,
        "run_id": f"sched-{batch[11:13]}{batch[14:16]}",
        **extra,
    }


def pick(scenario: "Scenario", plain: str, paraphrased: str) -> str:
    return paraphrased if scenario.paraphrase else plain


def partial_input(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "input batch incomplete: 9 of 12 partitions arrived",
        "only 9 of the 12 expected input partitions had landed",
    )
    manifests = files["batch_manifests.json"]["manifests"]
    manifests[-1].update({"partitions_arrived": 9, "count_check": "failed"})


def claimed_partial_input(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "input batch incomplete: 9 of 12 partitions arrived",
        "only 9 of the 12 expected input partitions had landed",
    )


def semantics_differ(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    contract = files["contracts.json"]["contracts"][0]
    contract["migration_note"] = (
        f"{n.old_field} was renamed to {n.new_field}. The unit changed from cents to whole currency units, "
        "so values are scaled differently."
    )
    contract["fields"][0]["unit"] = "USD"


def duplicate_keys(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = "warehouse job failed"
    message = pick(
        scenario,
        "join output exceeded the input rows by a factor of 4: the join key is not unique",
        "result grew to four times the input row count because the join key repeats",
    )
    add_job(files, n, {"reason": "resourcesExceeded", "message": message, "line": 20, "column": 5})
    files["batch_manifests.json"]["manifests"][-1]["duplicate_keys"] = 480


def column_typo(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    typo = n.old_field + "z"
    message = pick(
        scenario,
        f"Unrecognized name: {typo} at [20:12]",
        f"column {typo} could not be resolved (line 20, col 12)",
    )
    add_job(files, n, {"reason": "invalidQuery", "message": message, "line": 20, "column": 12, "field": typo})


def provider_outage(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "backend error 503 from the platform service; request failed",
        "the platform service answered 503 and the request was abandoned",
    )
    files["service_health.json"] = {
        "events": [
            {
                "event_id": "hv-2210",
                "service": n.producer,
                "region": "eu",
                "started_at": at(8, 58),
                "ended_at": None,
                "summary": "elevated error rates in the eu region",
            }
        ]
    }
    files["quota.json"] = {
        "quotas": [
            {
                "service": n.producer,
                "metric": "requests_per_minute",
                "limit": 1000,
                "usage": 240,
                "sampled_at": at(9, 0),
            }
        ]
    }


def quota_exhausted(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "quota exceeded for requests per minute",
        "the request was refused because the per-minute quota was used up",
    )
    files["service_health.json"] = {
        "events": [
            {
                "event_id": "hv-2190",
                "service": n.producer,
                "region": "eu",
                "started_at": at(8, 10),
                "ended_at": at(8, 40),
                "summary": "elevated error rates in the eu region",
            }
        ]
    }
    files["quota.json"] = {
        "quotas": [
            {
                "service": n.producer,
                "metric": "requests_per_minute",
                "limit": 1000,
                "usage": 1000,
                "sampled_at": at(9, 0),
            }
        ]
    }


def iam_removed(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        f"Access Denied: permission bigquery.tables.getData denied on table {n.source_table} for identity {n.identity}",
        f"403 forbidden: {n.identity} lacks permission bigquery.tables.getData on table {n.source_table}",
    )
    add_deploy(
        files,
        {
            "deploy_id": "dep-4502",
            "target": n.pipeline,
            "kind": "identity",
            "revision": "iam-r41",
            "previous_revision": "iam-r40",
            "deployed_at": at(8, 50),
            "summary": "entitlement change",
            "identity": n.identity,
            "permission": "bigquery.tables.getData",
            "resource": n.source_table,
            "change": "binding_removed",
        },
    )


def token_endpoint_unreachable(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "token endpoint unreachable: connection timed out after 30s while fetching credentials",
        "could not reach the token endpoint, the connection reset before credentials were returned",
    )
    add_deploy(
        files,
        {
            "deploy_id": "dep-4503",
            "target": n.pipeline,
            "kind": "identity",
            "revision": "iam-r42",
            "previous_revision": "iam-r41",
            "deployed_at": at(8, 50),
            "summary": "service identity key rotated",
            "identity": n.identity,
            "change": "key_rotated",
        },
    )


def memory_lowered(scenario: "Scenario", files: dict[str, Any], hour: int = 8, minute: int = 50) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "Out of memory: worker killed (OOM) at the 2Gi limit while shaping the batch",
        "the worker ran out of memory and was killed at its 2Gi limit while shaping the batch",
    )
    add_deploy(
        files,
        {
            "deploy_id": "dep-4510",
            "target": n.pipeline,
            "kind": "config",
            "revision": "cfg-13",
            "previous_revision": "cfg-12",
            "deployed_at": at(hour, minute),
            "summary": "worker sizing change",
            "setting": "worker_memory_limit",
            "previous_value": "8Gi",
            "new_value": "2Gi",
        },
    )


def memory_lowered_long_ago(scenario: "Scenario", files: dict[str, Any]) -> None:
    memory_lowered(scenario, files, 8, 0)


def throttled_source(scenario: "Scenario", files: dict[str, Any]) -> None:
    return None


def recovered_calls(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = "warehouse job failed"
    tz = "+01:00"
    files["api_attempts.jsonl"] = [
        {
            "ts": f"{DAY}T09:56:10{tz}",
            "service": n.producer,
            "batch": "09:00",
            "status": 503,
            "attempt": 1,
            "message": "dependency unavailable, retry later",
            "request_id": "rq-1",
        },
        {
            "ts": f"{DAY}T09:57:02{tz}",
            "service": n.producer,
            "batch": "09:00",
            "status": 200,
            "attempt": 2,
            "message": "ok",
            "request_id": "rq-1",
        },
    ]


def without_calls(scenario: "Scenario", files: dict[str, Any]) -> None:
    files["api_attempts.jsonl"] = []


def history_manifests(n: "Names", counts: list[int], latest: int) -> list[dict[str, Any]]:
    manifests = []
    for index, count in enumerate(counts):
        minutes = 30 * index
        stamp = at(4 + minutes // 60, minutes % 60)
        manifests.append(manifest_of(n, f"mf-h{index}", stamp, count))
    manifests.append(manifest_of(n, "mf-0900", at(9, 0), latest))
    return manifests


def row_count_anomaly(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "output row count check failed: 2.4M rows against about 1.2M expected",
        "the row count check rejected the output, twice the usual number of rows",
    )
    files["batch_manifests.json"] = {"manifests": history_manifests(n, [24] * 9, 48)}


def row_count_normal(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "output row count check failed: 1.3M rows against about 1.2M expected",
        "the row count check rejected the output, slightly above the usual number of rows",
    )
    files["batch_manifests.json"] = {
        "manifests": history_manifests(n, [22, 26, 24, 25, 23, 26, 24, 25, 24], 27)
    }


def row_count_thin_history(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = "output row count check failed: 2.4M rows against about 1.2M expected"
    files["batch_manifests.json"] = {"manifests": history_manifests(n, [24] * 3, 48)}


def stack_trace(scenario: "Scenario", files: dict[str, Any], hour: int = 8, minute: int = 50) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "Traceback (most recent call last): File shape.py line 88 in transform AttributeError: NoneType object has no attribute dtype",
        "Unhandled exception in transform at shape.py line 88: AttributeError, NoneType has no attribute dtype",
    )
    add_deploy(
        files,
        {
            "deploy_id": "dep-4520",
            "target": n.pipeline,
            "kind": "dependency",
            "revision": "tabular-lib 4.2.0",
            "previous_revision": "tabular-lib 4.1.9",
            "deployed_at": at(hour, minute),
            "summary": "dependency version bump",
        },
    )


def stack_trace_old_change(scenario: "Scenario", files: dict[str, Any]) -> None:
    stack_trace(scenario, files, 8, 0)


def unfamiliar(scenario: "Scenario", files: dict[str, Any]) -> None:
    n = scenario.names
    failing_run(files, n)["error"] = pick(
        scenario,
        "partition decorator resolved to the previous calendar day: no rows matched the batch filter",
        "the batch filter matched no rows because the partition date resolved one day early",
    )
    message = pick(
        scenario,
        "partition decorator resolved to the previous calendar day: no rows matched the batch filter",
        "the batch filter matched no rows because the partition date resolved one day early",
    )
    add_job(
        files,
        n,
        {"reason": "invalidQuery", "message": message, "line": 20, "column": 3, "field": "partition_date"},
    )
    files["batch_manifests.json"]["manifests"][-1]["duplicate_keys"] = 0


KINDS: dict[str, Callable[["Scenario", dict[str, Any]], None]] = {
    "dp_partial": partial_input,
    "dp_claimed": claimed_partial_input,
    "sc_semantics": semantics_differ,
    "sq_duplicates": duplicate_keys,
    "sq_typo": column_typo,
    "gc_outage": provider_outage,
    "gc_quota": quota_exhausted,
    "au_iam": iam_removed,
    "au_network": token_endpoint_unreachable,
    "if_memory": memory_lowered,
    "if_memory_old": memory_lowered_long_ago,
    "ap_throttled": throttled_source,
    "ap_recovered": recovered_calls,
    "ap_nocalls": without_calls,
    "dq_anomaly": row_count_anomaly,
    "dq_normal": row_count_normal,
    "dq_thin": row_count_thin_history,
    "fw_trace": stack_trace,
    "fw_trace_old": stack_trace_old_change,
    "unfamiliar": unfamiliar,
    "none": throttled_source,
}


def apply_kind(scenario: "Scenario", files: dict[str, Any]) -> None:
    KINDS[scenario.kind](scenario, files)
