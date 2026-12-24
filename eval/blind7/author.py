import json
import shutil
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CASES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
SURE, UNSURE = ["High", "Medium"], ["Low"]


def case(label: str, files: dict[str, Any], **want: Any) -> None:
    CASES[label] = (files, {"verdict": "REAL", "grades": SURE, "classes": [], "why": [], "fix": []} | want)


def nightly(task: str, clock: str, minutes: int, days: list[int], **last: Any) -> list[dict[str, Any]]:
    rows = [
        {
            "dag_id": "nightly",
            "task_id": task,
            "logical_date": f"2026-12-{d - 1:02d}",
            "start_date": f"2026-12-{d:02d}T{clock}:00Z",
            "end_date": f"2026-12-{d:02d}T{clock[:3]}{int(clock[3:]) + minutes:02d}:00Z",
            "state": "success",
        }
        for d in days
    ]
    rows[-1] |= last
    return rows


case(
    "r01_slot_quota",
    {
        "alert.json": {
            "title": "DAG nightly failed",
            "fired_at": "2026-12-18T02:20:00Z",
            "dag_id": "nightly",
            "severity": "critical",
        },
        "task_instances.json": nightly(
            "agg_basket", "02:05", 6, [16, 17, 18], state="failed", end_date="2026-12-18T02:06:00Z"
        ),
        "bq_jobs.json": [
            {
                "job_id": "bqjob_r19",
                "task_id": "agg_basket",
                "state": "DONE",
                "creation_time": "2026-12-18T02:05:10Z",
                "end_time": "2026-12-18T02:05:50Z",
                "error_result": {
                    "reason": "quotaExceeded",
                    "message": "Quota exceeded: Your project exceeded quota for concurrent queries that use the BigQuery API.",
                },
            }
        ],
        "quota_usage.csv": "service,metric,limit,usage,observed_at\n"
        "bigquery,concurrent_queries,100,100,2026-12-18T02:05:00Z\n"
        "bigquery,query_usage_per_day_tib,200,61,2026-12-18T02:05:00Z\n",
    },
    first="agg_basket",
    classes=["gcp_service", "infra_config"],
    why=["quota"],
    fix=["concurrent_queries|concurrent"],
)
case(
    "r02_consumer_release",
    {
        "alert.json": {
            "alert_name": "Consumer error rate above 20%",
            "triggered_at": "2026-12-18T15:10:00Z",
            "service": "parcel-events-consumer",
        },
        "logs.jsonl": "\n".join(
            json.dumps(r)
            for r in [
                {
                    "timestamp": "2026-12-18T14:20:00Z",
                    "service": "parcel-events-consumer",
                    "severity": "INFO",
                    "message": "processed 500 messages",
                },
                *[
                    {
                        "timestamp": f"2026-12-18T15:0{m}:00Z",
                        "service": "parcel-events-consumer",
                        "severity": "ERROR",
                        "message": 'Traceback (most recent call last):\n  File "/app/consumer/handler.py", line 88, in handle\n'
                        "    weight = payload['weight_g'] / 1000\nTypeError: unsupported operand type(s) for /: 'str' and 'int'",
                    }
                    for m in range(1, 9)
                ],
            ]
        ),
        "releases.json": [
            {
                "service": "parcel-events-consumer",
                "version": "v4.2.0",
                "previous_version": "v4.1.9",
                "released_at": "2026-12-18T14:55:00Z",
                "description": "Convert weights to kilograms in the handler",
            }
        ],
    },
    first="parcel-events-consumer",
    classes=["framework_defect", "schema_contract", "data_quality", "infra_config"],
    why=["TypeError", "v4.2.0"],
    fix=["v4.1.9"],
)
case(
    "r03_loaded_twice",
    {
        "alert.json": {
            "alert_name": "Row count doubled",
            "triggered_at": "2026-12-18T05:00:00Z",
            "table": "dw.payments",
            "metric": "row_count",
            "description": "dw.payments has twice the usual number of rows for 2026-12-17",
        },
        "row_counts.csv": "table,batch_date,row_count\n"
        + "".join(
            f"dw.payments,2026-12-{d:02d},{n}\n"
            for d, n in [(12, 88120), (13, 87955), (14, 88410), (15, 88002), (16, 88230), (17, 176480)]
        ),
        "runs.csv": "task,batch_date,started_at,finished_at,status\n"
        "load_payments,2026-12-15,2026-12-16T04:00:00Z,2026-12-16T04:05:00Z,success\n"
        "load_payments,2026-12-16,2026-12-17T04:00:00Z,2026-12-17T04:05:00Z,success\n"
        "load_payments,2026-12-17,2026-12-18T04:00:00Z,2026-12-18T04:05:00Z,success\n"
        "load_payments,2026-12-17,2026-12-18T04:31:00Z,2026-12-18T04:36:00Z,success\n",
        "lineage.csv": "source,target\nlanding.payments,load_payments\nload_payments,dw.payments\n",
    },
    first=[
        "load_payments",
        "dw.payments",
    ],
    classes=["data_quality", "data_pipeline"],
    why=["176480|two|more than once|twice"],
    fix=["load_payments|dw.payments"],
)
case(
    "r04_incomplete_delivery",
    {
        "alert.json": {
            "alert_name": "Task failed: build_claims",
            "triggered_at": "2026-12-18T03:12:00Z",
            "task_id": "build_claims",
            "dag_id": "nightly",
        },
        "task_instances.json": nightly(
            "build_claims",
            "03:10",
            8,
            [16, 17, 18],
            state="failed",
            end_date="2026-12-18T03:11:00Z",
            error="AssertionError: expected 24 hourly files in landing/claims/2026-12-17, found 17",
        ),
        "deliveries.json": [
            {
                "dataset": "landing.claims",
                "batch_date": f"2026-12-{d}",
                "expected_files": 24,
                "received_files": n,
                "last_file_at": f"2026-12-{d + 1}T00:40:00Z",
            }
            for d, n in [(15, 24), (16, 24), (17, 17)]
        ],
        "lineage.json": {
            "edges": [
                {"from": "landing.claims", "to": "build_claims"},
                {"from": "build_claims", "to": "dw.claims"},
            ]
        },
    },
    first="build_claims",
    classes=["upstream_dependency", "data_pipeline", "data_quality"],
    why=["17", "24"],
    fix=["landing.claims"],
)
case(
    "r05_type_change",
    {
        "alert.json": {
            "alert_name": "Load failed",
            "triggered_at": "2026-12-18T01:31:00Z",
            "task": "load_meters",
        },
        "error.txt": "2026-12-18T01:30:40Z ERROR load_meters: Provided Schema does not match Table acme:iot.meters. "
        "Field reading has changed type from FLOAT to STRING\n",
        "runs.json": [
            {
                "task": "load_meters",
                "start": "2026-12-17T01:30:00Z",
                "end": "2026-12-17T01:33:00Z",
                "state": "success",
            },
            {
                "task": "load_meters",
                "start": "2026-12-18T01:30:00Z",
                "end": "2026-12-18T01:30:41Z",
                "state": "failed",
            },
        ],
        "schema_before.json": [
            {"name": "meter", "type": "STRING", "mode": "REQUIRED"},
            {"name": "reading", "type": "FLOAT", "mode": "NULLABLE"},
        ],
        "schema_after.json": [
            {"name": "meter", "type": "STRING", "mode": "REQUIRED"},
            {"name": "reading", "type": "STRING", "mode": "NULLABLE"},
        ],
        "producer_deploys.json": [
            {
                "service": "meter-gateway",
                "version": "7.0.0",
                "previous_version": "6.4.2",
                "deployed_at": "2026-12-17T19:00:00Z",
                "notes": "Send readings with their unit, e.g. '12.4 kWh'",
            }
        ],
    },
    first="load_meters",
    classes=["schema_contract"],
    why=["reading"],
    fix=["reading"],
)
case(
    "r06_region_moved",
    {
        "alert.yaml": "alert: Export task failed\nat: 2026-12-18T04:45:00Z\ntask: export_tariffs\nseverity: high\n",
        "runs.yaml": "- task: export_tariffs\n  started_at: 2026-12-17T04:40:00Z\n  ended_at: 2026-12-17T04:43:00Z\n"
        "  status: success\n- task: export_tariffs\n  started_at: 2026-12-18T04:40:00Z\n  ended_at: 2026-12-18T04:40:20Z\n"
        "  status: failed\n  error: 'Cannot read and write in different locations: source: EU, destination: US'\n",
        "changes.yaml": "- changed_at: 2026-12-17T11:20:00Z\n  target: export_tariffs\n  setting: export_bucket_location\n"
        "  previous_value: EU\n  new_value: US\n  change_id: INF-77\n",
    },
    first="export_tariffs",
    classes=["infra_config", "gcp_service"],
    why=["locations", "INF-77|export_bucket_location"],
    fix=["export_bucket_location", "EU"],
)
case(
    "r07_rotated_secret",
    {
        "alert.json": {
            "alert_name": "Extract failed",
            "triggered_at": "2026-12-18T00:22:00Z",
            "task": "extract_policies",
        },
        "extract_policies.log": "2026-12-18T00:20:03Z INFO connecting to policies-db.corp:5432 as svc_extract\n"
        '2026-12-18T00:20:04Z ERROR psycopg2.OperationalError: FATAL: password authentication failed for user "svc_extract"\n',
        "runs.csv": "task,started_at,ended_at,status\n"
        "extract_policies,2026-12-17T00:20:00Z,2026-12-17T00:26:00Z,success\n"
        "extract_policies,2026-12-18T00:20:00Z,2026-12-18T00:20:05Z,failed\n",
        "change_log.csv": "time,component,change,by\n"
        "2026-12-17T17:00:00Z,extract_policies,Rotated secret policies-db-password from version 6 to version 7,secops\n",
    },
    first="extract_policies",
    classes=["auth_permissions"],
    why=["password authentication failed"],
    fix=["policies-db-password|secret|password|credential"],
)
case(
    "r08_silent_logic_change",
    {
        "alert.json": {
            "alert_name": "Revenue drop",
            "triggered_at": "2026-12-18T06:15:00Z",
            "table": "mart.revenue_day",
            "metric": "sum_revenue",
            "description": "sum_revenue is 38% below normal for 2026-12-17",
        },
        "metrics.csv": "table,date,metric,value\n"
        + "".join(
            f"mart.revenue_day,2026-12-{d:02d},sum_revenue,{v}\nmart.sales,2026-12-{d:02d},row_count,{r}\n"
            for d, v, r in [
                (9, 50120, 9010),
                (10, 49880, 8990),
                (11, 50410, 9050),
                (12, 50005, 9002),
                (13, 49950, 8975),
                (14, 50230, 9021),
                (15, 50075, 9013),
                (16, 50190, 9018),
                (17, 31060, 9007),
            ]
        ),
        "commits.txt": "commit 9ac4e21f77\nAuthor: dev <dev@acme.example>\nDate:   Thu Dec 17 16:40:00 2026 +0000\n\n"
        "    Use inner join for stores\n\ndiff --git a/sql/build_revenue.sql b/sql/build_revenue.sql\n"
        "--- a/sql/build_revenue.sql\n+++ b/sql/build_revenue.sql\n@@ -1,5 +1,5 @@\n"
        " SELECT s.day, SUM(s.amount) AS revenue\n FROM mart.sales s\n-LEFT JOIN ref.stores r ON r.id = s.store_id\n"
        "+JOIN ref.stores r ON r.id = s.store_id\n GROUP BY s.day\n",
        "runs.json": [
            {
                "task": "build_revenue",
                "start": f"2026-12-{d}T06:00:00Z",
                "end": f"2026-12-{d}T06:04:00Z",
                "status": "success",
            }
            for d in (16, 17, 18)
        ],
        "lineage.json": [
            {"from": "mart.sales", "to": "build_revenue"},
            {"from": "build_revenue", "to": "mart.revenue_day"},
        ],
    },
    first="build_revenue",
    classes=["sql_transformation"],
    why=["9ac4e21f77|JOIN|build_revenue"],
    fix=["build_revenue"],
)
case(
    "r09_retry_healed",
    {
        "alert.json": {
            "alert_name": "Task failed",
            "triggered_at": "2026-12-18T07:06:00Z",
            "task_id": "sync_ledger",
            "dag_id": "nightly",
        },
        "task_tries.json": [
            {
                "dag_id": "nightly",
                "task_id": "sync_ledger",
                "logical_date": "2026-12-17",
                "try_number": 1,
                "start_date": "2026-12-18T07:00:00Z",
                "end_date": "2026-12-18T07:05:00Z",
                "state": "failed",
                "error": "requests.exceptions.ReadTimeout: read timed out",
            },
            {
                "dag_id": "nightly",
                "task_id": "sync_ledger",
                "logical_date": "2026-12-17",
                "try_number": 2,
                "start_date": "2026-12-18T07:10:00Z",
                "end_date": "2026-12-18T07:14:00Z",
                "state": "success",
            },
        ],
    },
    first="sync_ledger",
    verdict="RECOVERED",
    grades=["High", "Medium", "Low"],
    status=["proposed_not_applied", "withheld_pending_evidence", "none"],
    why=["timed out"],
)
case(
    "r10_port_closed",
    {
        "alert.json": {
            "alert_name": "CDC reader down",
            "triggered_at": "2026-12-18T10:31:00Z",
            "task": "read_binlog",
        },
        "runs.json": [
            {
                "task": "read_binlog",
                "start": "2026-12-18T09:00:00Z",
                "end": "2026-12-18T09:20:00Z",
                "status": "succeeded",
            },
            {
                "task": "read_binlog",
                "start": "2026-12-18T10:00:00Z",
                "end": "2026-12-18T10:30:00Z",
                "status": "failed",
                "error": "Connection to billing-db.corp:3306 timed out (connect timeout=30)",
            },
        ],
        "firewall_audit.json": [
            {
                "time": "2026-12-18T09:41:00Z",
                "resource": "vpc-data/allow-egress-db",
                "field": "allowed_ports",
                "old": "3306,5432",
                "new": "5432",
                "actor": "netops",
            }
        ],
    },
    first="read_binlog",
    classes=["infra_config", "auth_permissions"],
    why=["billing-db.corp", "3306"],
    fix=["allowed_ports|3306"],
)
case(
    "r11_two_changes",
    {
        "alert.json": {
            "alert_name": "Job failed",
            "triggered_at": "2026-12-18T13:05:00Z",
            "job": "score_churn",
        },
        "runs.json": [
            {
                "job": "score_churn",
                "start": "2026-12-17T13:00:00Z",
                "end": "2026-12-17T13:12:00Z",
                "status": "ok",
            },
            {
                "job": "score_churn",
                "start": "2026-12-18T13:00:00Z",
                "end": "2026-12-18T13:01:00Z",
                "status": "failed",
                "error": 'Traceback (most recent call last):\n  File "/opt/venv/lib/python3.11/site-packages/sklearn/utils/validation.py", '
                "line 1050, in check_array\nAttributeError: module 'numpy' has no attribute 'float'",
            },
        ],
        "deploys.csv": "deployed_at,target,kind,package,from_version,to_version\n"
        "2026-12-18T08:00:00Z,score_churn,dependency,numpy,1.23.5,2.0.1\n"
        "2026-12-18T09:00:00Z,score_churn,dependency,rich,13.7.0,13.8.0\n",
    },
    first="score_churn",
    classes=["framework_defect"],
    why=["numpy", "2.0.1"],
    fix=["numpy", "1.23.5"],
)
case(
    "r12_log_lost",
    {
        "alert.json": {
            "alert_name": "Task failed",
            "triggered_at": "2026-12-18T09:20:00Z",
            "task": "pack_reports",
        },
        "runs.csv": "task,started_at,ended_at,status\n"
        "pack_reports,2026-12-17T09:15:00Z,2026-12-17T09:18:00Z,success\n"
        "pack_reports,2026-12-18T09:15:00Z,2026-12-18T09:16:00Z,failed\n",
        "note.md": "The log bucket was cleaned up this morning, so the output of the failed run is gone. Bob thinks it is DNS.\n",
    },
    first="pack_reports",
    grades=UNSURE,
    status=["withheld_pending_evidence"],
    forbid=["DNS"],
    fix=["log|error output"],
)


def names() -> list[str]:
    found = {
        n for _, w in CASES.values() for n in ([w["first"]] if isinstance(w["first"], str) else w["first"])
    }
    found |= {
        "dw.payments",
        "landing.claims",
        "iot.meters",
        "meter-gateway",
        "export_bucket_location",
        "INF-77",
    }
    found |= {"svc_extract", "mart.revenue_day", "ref.stores", "billing-db.corp", "policies-db", "weight_g"}
    return sorted(found)


def write() -> None:
    root = HERE / "folders"
    shutil.rmtree(root, ignore_errors=True)
    for label, (files, _) in CASES.items():
        for name, body in files.items():
            target = root / label / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body if isinstance(body, str) else json.dumps(body, indent=1) + "\n")
    (HERE / "_identifiers.txt").write_text("\n".join(names()) + "\n")
    expected = HERE / "expected.json"
    if not expected.exists():
        answers = {k: w for k, (_, w) in CASES.items()}
        expected.write_text(json.dumps({"cases": answers}, indent=1) + "\n")


if __name__ == "__main__":
    write()
    print(f"{len(CASES)} folders in {HERE / 'folders'}")
