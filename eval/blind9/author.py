import json
from typing import Any

from eval.blind8.author import HERE as FIELD
from eval.blind8.author import write_suite

HERE = FIELD.parent / "blind9"
CASES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
SURE, UNSURE = ["High", "Medium"], ["Medium", "Low"]


def case(label: str, files: dict[str, Any], **want: Any) -> None:
    CASES[label] = (files, {"verdict": "REAL", "grades": SURE, "classes": [], "why": [], "fix": []} | want)


def csv(head: str, rows: list[tuple[Any, ...]]) -> str:
    return "\n".join([head, *(",".join(map(str, r)) for r in rows)]) + "\n"


def runs(task: str, days: list[str], clock: str = "04:00", minutes: int = 9) -> list[dict[str, Any]]:
    return [
        {
            "dag_id": f"{task}_dag",
            "task_id": task,
            "logical_date": f"{d}T{clock}:00Z",
            "start_date": f"{d}T{clock}:08Z",
            "end_date": f"{d}T{clock[:3]}{int(clock[3:]) + minutes:02d}:00Z",
            "state": "success",
            "try_number": 1,
        }
        for d in days
    ]


MARCH = [f"2026-03-{d:02d}" for d in range(9, 19)]

case(
    "h01_join_change_lost_rows",
    {
        "alert.json": {
            "title": "Row count of mart.policy_daily far below normal",
            "fired_at": "2026-03-18T05:00:00Z",
            "table": "mart.policy_daily",
        },
        "task_instances.json": runs("build_policy_daily", MARCH),
        "table_stats.csv": csv(
            "table,run_date,row_count,measured_at",
            [
                ("mart.policy_daily", d, 8120 + 13 * n if n < 9 else 5033, f"{d}T04:20:00Z")
                for n, d in enumerate(MARCH)
            ]
            + [("raw.policies", d, 9010 + 11 * n, f"{d}T03:30:00Z") for n, d in enumerate(MARCH)],
        ),
        "lineage.csv": csv(
            "upstream,downstream",
            [("raw.policies", "build_policy_daily"), ("build_policy_daily", "mart.policy_daily")],
        ),
        "deployments.csv": csv(
            "service,version,deployed_at,summary",
            [
                (
                    "build_policy_daily",
                    "r118",
                    "2026-03-17T15:10:00Z",
                    "join brokers with INNER JOIN instead of LEFT JOIN",
                )
            ],
        ),
    },
    first=["build_policy_daily", "mart.policy_daily"],
    classes=["sql_transformation", "data_quality"],
    why=["r118|INNER JOIN|build_policy_daily"],
    fix=["r118|build_policy_daily"],
    forbid=["input was already abnormal"],
)
case(
    "h02_retry_wrote_twice",
    {
        "alert.json": {
            "title": "core.shipments_daily has double the usual rows",
            "fired_at": "2026-03-18T05:30:00Z",
            "table": "core.shipments_daily",
        },
        "task_runs.csv": csv(
            "pipeline,task,batch,attempt,status,started_at,ended_at,rows_written",
            [
                *[
                    (
                        "ship",
                        "load_shipments",
                        d,
                        1,
                        "success",
                        f"{d}T04:00:05Z",
                        f"{d}T04:08:00Z",
                        5200 + 7 * n,
                    )
                    for n, d in enumerate(MARCH[:-1])
                ],
                (
                    "ship",
                    "load_shipments",
                    "2026-03-18",
                    1,
                    "failed",
                    "2026-03-18T04:00:05Z",
                    "2026-03-18T04:09:00Z",
                    5260,
                ),
                (
                    "ship",
                    "load_shipments",
                    "2026-03-18",
                    2,
                    "success",
                    "2026-03-18T04:15:05Z",
                    "2026-03-18T04:23:00Z",
                    5260,
                ),
            ],
        ),
        "table_stats.csv": csv(
            "table,run_date,row_count,measured_at",
            [
                ("core.shipments_daily", d, 5200 + 7 * n if n < 9 else 10520, f"{d}T04:40:00Z")
                for n, d in enumerate(MARCH)
            ],
        ),
        "lineage.csv": csv("upstream,downstream", [("load_shipments", "core.shipments_daily")]),
    },
    first=["load_shipments", "core.shipments_daily"],
    classes=["data_quality", "data_pipeline"],
    why=["twice|more than once|attempt|retr"],
    fix=["load_shipments|core.shipments_daily"],
    forbid=["input was already abnormal"],
)
WORKDAYS = ["2026-02-26", "2026-02-27", "2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06"]
WORKDAYS += ["2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12", "2026-03-13"]
case(
    "h03_quiet_saturday",
    {
        "alert.json": {
            "title": "ledger_postings is stale",
            "message": "ledger_postings has not been updated for 30 hours",
            "fired_at": "2026-03-14T14:00:00Z",
            "table": "ledger_postings",
        },
        "task_instances.json": runs("post_ledger", WORKDAYS, "08:00"),
        "lineage.csv": csv("upstream,downstream", [("post_ledger", "ledger_postings")]),
    },
    verdict="FALSE_ALARM",
    first="any",
    grades=["High", "Medium", "Low"],
    status=["none"],
)
case(
    "h04_missed_monday",
    {
        "alert.json": {
            "title": "ledger_postings is stale",
            "message": "ledger_postings has not been updated for 78 hours",
            "fired_at": "2026-03-16T14:00:00Z",
            "table": "ledger_postings",
        },
        "task_instances.json": runs("post_ledger", WORKDAYS, "08:00"),
        "lineage.csv": csv("upstream,downstream", [("post_ledger", "ledger_postings")]),
    },
    first="post_ledger",
    classes=["data_pipeline"],
    why=["did not start|never started", "2026-03-16"],
    fix=["post_ledger"],
)
case(
    "h05_source_really_dropped",
    {
        "alert.json": {
            "title": "Row count of mart.claims_daily far below normal",
            "fired_at": "2026-03-18T05:00:00Z",
            "table": "mart.claims_daily",
        },
        "task_instances.json": runs("build_claims_daily", MARCH),
        "table_stats.csv": csv(
            "table,run_date,row_count,measured_at",
            [
                ("mart.claims_daily", d, 7000 + 9 * n if n < 9 else 3100, f"{d}T04:20:00Z")
                for n, d in enumerate(MARCH)
            ]
            + [
                ("raw.claims", d, 7400 + 9 * n if n < 9 else 3240, f"{d}T03:30:00Z")
                for n, d in enumerate(MARCH)
            ],
        ),
        "lineage.csv": csv(
            "upstream,downstream",
            [("raw.claims", "build_claims_daily"), ("build_claims_daily", "mart.claims_daily")],
        ),
        "deployments.csv": csv(
            "service,version,deployed_at,summary",
            [("build_claims_daily", "r77", "2026-03-17T12:00:00Z", "rename a comment")],
        ),
    },
    first=["raw.claims", "mart.claims_daily", "build_claims_daily"],
    classes=["data_quality", "upstream_dependency", "data_pipeline"],
    why=["raw.claims", "3240"],
    fix=["raw.claims"],
    forbid=["r77 (?:caused|changed)"],
)


def jobs(
    good: str, bad: str, error: dict[str, str], who: str, query: str, table: str
) -> list[dict[str, Any]]:
    project, dataset, name = table.split(".")
    return [
        {
            "kind": "bigquery#job",
            "id": f"{project}:EU.{j}",
            "jobReference": {"projectId": project, "jobId": j, "location": "EU"},
            "user_email": who,
            "configuration": {
                "jobType": "QUERY",
                "labels": {"airflow-dag": "nightly", "airflow-task": "stage_invoices"},
                "query": {
                    "query": query,
                    "destinationTable": {"projectId": project, "datasetId": "stage", "tableId": "invoices"},
                },
            },
            "status": {"state": "DONE"} | ({"errorResult": error, "errors": [error]} if j == bad else {}),
            "statistics": {
                "creationTime": str(start),
                "startTime": str(start + 500),
                "endTime": str(start + 9000),
                "query": {
                    "referencedTables": [{"projectId": project, "datasetId": dataset, "tableId": name}]
                },
            },
        }
        for j, start in ((good, 1773720000000), (bad, 1773806400000))
    ]


case(
    "h06_lost_read_role",
    {
        "jobs_list.json": jobs(
            "bqj_a1",
            "bqj_a2",
            {
                "reason": "accessDenied",
                "message": "Access Denied: Table fin-lake:landing.invoices: User does not have permission to query table fin-lake:landing.invoices, or perhaps it does not exist.",
            },
            "stage-runner@fin-lake.iam.gserviceaccount.com",
            "select * from `fin-lake.landing.invoices`",
            "fin-lake.landing.invoices",
        ),
        "iam_audit.json": [
            {
                "logName": "projects/fin-lake/logs/cloudaudit.googleapis.com%2Factivity",
                "insertId": "k2",
                "timestamp": "2026-03-17T18:05:00Z",
                "severity": "NOTICE",
                "resource": {"type": "project", "labels": {"project_id": "fin-lake"}},
                "protoPayload": {
                    "@type": "type.googleapis.com/google.cloud.audit.AuditLog",
                    "serviceName": "cloudresourcemanager.googleapis.com",
                    "methodName": "SetIamPolicy",
                    "resourceName": "projects/fin-lake",
                    "authenticationInfo": {"principalEmail": "ops@fin-lake.example"},
                    "serviceData": {
                        "policyDelta": {
                            "bindingDeltas": [
                                {
                                    "action": "REMOVE",
                                    "role": "roles/bigquery.dataEditor",
                                    "member": "serviceAccount:stage-runner@fin-lake.iam.gserviceaccount.com",
                                }
                            ]
                        }
                    },
                },
            }
        ],
    },
    first="stage_invoices",
    classes=["auth_permissions"],
    why=["bigquery.dataEditor", "stage-runner"],
    fix=["bigquery.dataEditor"],
    forbid=["identity of the failing operation is not named"],
)
case(
    "h07_jobs_api_renamed_column",
    {
        "jobs_list.json": jobs(
            "bqj_b1",
            "bqj_b2",
            {"reason": "invalidQuery", "message": "Unrecognized name: discount_pct at [1:20]"},
            "stage-runner@fin-lake.iam.gserviceaccount.com",
            "select invoice_id, discount_pct from `fin-lake.landing.invoices`",
            "fin-lake.landing.invoices",
        ),
        "columns.csv": csv(
            "table_name,column_name,data_type,is_nullable,captured_at",
            [
                ("landing.invoices", c, t, "YES", at)
                for at, last in (
                    ("2026-03-17T03:50:00Z", "discount_pct"),
                    ("2026-03-18T03:50:00Z", "discount_rate"),
                )
                for c, t in (("invoice_id", "STRING"), (last, "FLOAT64"))
            ],
        ),
    },
    first="stage_invoices",
    classes=["schema_contract"],
    why=["discount_pct", "discount_rate"],
    fix=["discount_rate|discount_pct"],
)
case(
    "h08_cache_refuses_writes",
    {
        "session-store.log": "".join(
            f"2026-03-18T10:{m:02d}:00Z INFO session-store stored {900 + m} sessions\n" for m in range(0, 30)
        )
        + "2026-03-18T10:30:12Z WARN session-store write latency rising\n"
        "2026-03-18T10:31:40Z ERROR session-store redis.exceptions.OutOfMemoryError: OOM command not allowed when used memory > 'maxmemory'.\n"
        "2026-03-18T10:32:02Z ERROR session-store write of batch 1041 failed, 1 of 1 attempts used\n"
    },
    first="session-store",
    why=["memory|maxmemory"],
    fix=["memory|maxmemory|session-store"],
)
case(
    "h09_nothing_wrong",
    {
        "alert.json": {
            "title": "Row count check on mart.visits_daily",
            "rule": "row_count below 7000",
            "fired_at": "2026-03-18T05:00:00Z",
            "table": "mart.visits_daily",
        },
        "task_instances.json": runs("build_visits_daily", MARCH),
        "table_stats.csv": csv(
            "table,run_date,row_count,measured_at",
            [("mart.visits_daily", d, 8800 + (37 * n) % 90, f"{d}T04:20:00Z") for n, d in enumerate(MARCH)],
        ),
        "lineage.csv": csv("upstream,downstream", [("build_visits_daily", "mart.visits_daily")]),
    },
    verdict="FALSE_ALARM",
    first="any",
    grades=["High", "Medium", "Low"],
    status=["none"],
)
case(
    "h10_fewer_partitions",
    {
        "task_instances.json": [
            *runs("rollup_events", MARCH[6:9], "02:00", 20),
            {
                "dag_id": "rollup_events_dag",
                "task_id": "rollup_events",
                "logical_date": "2026-03-18T02:00:00Z",
                "start_date": "2026-03-18T02:00:08Z",
                "end_date": "2026-03-18T02:07:00Z",
                "state": "failed",
                "try_number": 1,
            },
        ],
        "rollup_events.conf.old": "spark.executor.memory=8g\nspark.sql.shuffle.partitions=1200\nspark.eventLog.enabled=true\n",
        "rollup_events.conf.new": "spark.executor.memory=8g\nspark.sql.shuffle.partitions=40\nspark.eventLog.enabled=true\n",
        "rollup_events.log": "2026-03-18T02:00:10Z INFO rollup_events Running Spark version 3.5.1\n"
        "2026-03-18T02:05:12Z WARN rollup_events TaskSetManager: Lost task 3.0 in stage 4.0: java.lang.OutOfMemoryError: Java heap space\n"
        "2026-03-18T02:07:00Z ERROR rollup_events Job aborted due to stage failure: java.lang.OutOfMemoryError: Java heap space\n",
    },
    first="rollup_events",
    classes=["infra_config"],
    why=["memory", "shuffle.partitions"],
    fix=["shuffle.partitions"],
)
case(
    "h11_dbt_under_an_orchestrator",
    {
        "task_instances.json": [
            *runs("dbt_build_finance", MARCH[7:9]),
            {
                "dag_id": "dbt_build_finance_dag",
                "task_id": "dbt_build_finance",
                "logical_date": "2026-03-18T04:00:00Z",
                "start_date": "2026-03-18T04:00:08Z",
                "end_date": "2026-03-18T04:03:00Z",
                "state": "failed",
                "try_number": 1,
            },
        ],
        "run_results.json": {
            "metadata": {
                "dbt_schema_version": "https://schemas.getdbt.com/dbt/run-results/v6.json",
                "generated_at": "2026-03-18T04:02:55Z",
            },
            "results": [
                {
                    "status": "error",
                    "timing": [
                        {
                            "name": "execute",
                            "started_at": "2026-03-18T04:02:10Z",
                            "completed_at": "2026-03-18T04:02:50Z",
                        }
                    ],
                    "message": "Database Error in model fct_margin (models/fct_margin.sql)\n  Division by zero: unit_price / quantity",
                    "unique_id": "model.finance.fct_margin",
                    "relation_name": "fin.fct_margin",
                }
            ],
        },
    },
    first=["fct_margin", "dbt_build_finance"],
    classes=["sql_transformation", "data_quality"],
    why=["[Dd]ivision by zero|divi"],
    fix=["fct_margin|quantity|zero"],
    grades=UNSURE,
)
case(
    "h12_retry_did_no_harm",
    {
        "alert.json": {
            "title": "load_tariffs attempt failed",
            "fired_at": "2026-03-18T04:10:00Z",
            "task": "load_tariffs",
        },
        "task_runs.csv": csv(
            "pipeline,task,batch,attempt,status,started_at,ended_at,error",
            [
                *[
                    ("tar", "load_tariffs", d, 1, "success", f"{d}T04:00:05Z", f"{d}T04:08:00Z", "")
                    for d in MARCH[:-1]
                ],
                (
                    "tar",
                    "load_tariffs",
                    "2026-03-18",
                    1,
                    "failed",
                    "2026-03-18T04:00:05Z",
                    "2026-03-18T04:09:00Z",
                    "connection reset by peer",
                ),
                (
                    "tar",
                    "load_tariffs",
                    "2026-03-18",
                    2,
                    "success",
                    "2026-03-18T04:15:05Z",
                    "2026-03-18T04:23:00Z",
                    "",
                ),
            ],
        ),
        "table_stats.csv": csv(
            "table,run_date,row_count,measured_at",
            [("core.tariffs", d, 410 + n, f"{d}T04:40:00Z") for n, d in enumerate(MARCH)],
        ),
        "lineage.csv": csv("upstream,downstream", [("load_tariffs", "core.tariffs")]),
    },
    verdict="RECOVERED",
    first=["load_tariffs"],
    grades=["High", "Medium", "Low"],
    forbid=["twice|more than once|duplicate"],
    status=["none", "withheld_pending_evidence", "proposed_not_applied"],
)
case(
    "h13_disk_full",
    {
        "task_runs.csv": csv(
            "pipeline,task,batch,attempt,status,started_at,ended_at,error",
            [
                *[
                    ("gis", "index_addresses", d, 1, "success", f"{d}T04:00:05Z", f"{d}T04:08:00Z", "")
                    for d in MARCH[:-1]
                ],
                (
                    "gis",
                    "index_addresses",
                    "2026-03-18",
                    1,
                    "failed",
                    "2026-03-18T04:00:05Z",
                    "2026-03-18T04:05:00Z",
                    "psycopg.errors.DiskFull: could not extend file base/16401/9120: No space left on device",
                ),
            ],
        ),
        "deployments.csv": csv(
            "service,version,deployed_at,summary",
            [("checkout-web", "4.9.1", "2026-03-18T03:55:00Z", "new button colour")],
        ),
    },
    first="index_addresses",
    classes=["infra_config", "data_pipeline"],
    why=["space|disk"],
    fix=["space|disk"],
    forbid=["checkout-web"],
)
case(
    "h14_hourly_gap_is_normal",
    {
        "alert.json": {
            "title": "branch_sales is stale",
            "message": "branch_sales has not been updated for 7 hours",
            "fired_at": "2026-03-18T02:00:00Z",
            "table": "branch_sales",
        },
        "task_instances.json": [
            r
            for day in MARCH[-4:-1]
            for hour in range(8, 20)
            for r in runs("pull_branch_sales", [day], f"{hour:02d}:00", 5)
        ],
        "lineage.csv": csv("upstream,downstream", [("pull_branch_sales", "branch_sales")]),
    },
    verdict="FALSE_ALARM",
    first="any",
    grades=["High", "Medium", "Low"],
    status=["none"],
)

NAMES = ["mart.policy_daily", "raw.policies", "core.shipments_daily", "ledger_postings", "raw.claims"]
NAMES += ["mart.claims_daily", "stage-runner", "fin-lake", "landing.invoices", "discount_pct", "branch_sales"]


if __name__ == "__main__":
    print(json.dumps(write_suite(HERE, CASES, NAMES)))
