import json
import shutil
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SURE = ["High", "Medium"]
ANY = ["High", "Medium", "Low"]
FILES: dict[str, dict[str, Any]] = {}


def w(label: str, name: str, body: Any) -> None:
    FILES.setdefault(label, {})[name] = body


def ti(
    dag: str, task: str, day: str, state: str, start: str, end: str, n: int = 1, **more: Any
) -> dict[str, Any]:
    return {
        "dag_id": dag,
        "task_id": task,
        "dag_run_id": f"scheduled__{day}",
        "execution_date": day,
        "state": state,
        "try_number": n,
        "start_date": start,
        "end_date": end,
        **more,
    }


w(
    "s1_dbt_rename",
    "airflow_task_instances.json",
    {
        "task_instances": [
            ti(
                "crm_daily",
                "load_hubspot_contacts",
                "2026-11-09T04:00:00+00:00",
                "success",
                "2026-11-09T04:00:05+00:00",
                "2026-11-09T04:06:00+00:00",
            ),
            ti(
                "crm_daily",
                "dbt_run_dim_customer",
                "2026-11-09T04:00:00+00:00",
                "success",
                "2026-11-09T04:06:10+00:00",
                "2026-11-09T04:08:00+00:00",
            ),
            ti(
                "crm_daily",
                "load_hubspot_contacts",
                "2026-11-10T04:00:00+00:00",
                "success",
                "2026-11-10T04:00:05+00:00",
                "2026-11-10T04:06:11+00:00",
            ),
            ti(
                "crm_daily",
                "dbt_run_dim_customer",
                "2026-11-10T04:00:00+00:00",
                "failed",
                "2026-11-10T04:06:20+00:00",
                "2026-11-10T04:06:58+00:00",
            ),
        ]
    },
)
w(
    "s1_dbt_rename",
    "run_results.json",
    {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/run-results/v6.json",
            "dbt_version": "1.9.1",
            "generated_at": "2026-11-10T04:06:55Z",
            "invocation_id": "b1",
        },
        "results": [
            {
                "status": "error",
                "timing": [
                    {
                        "name": "execute",
                        "started_at": "2026-11-10T04:06:30Z",
                        "completed_at": "2026-11-10T04:06:52Z",
                    }
                ],
                "thread_id": "Thread-1",
                "execution_time": 22.1,
                "message": "Database Error in model dim_customer (models/marts/dim_customer.sql)\n  000904 (42000): SQL compilation error: error line 7 at position 4\n  invalid identifier 'LIFECYCLE_STAGE'",
                "failures": None,
                "unique_id": "model.crm.dim_customer",
                "relation_name": "ANALYTICS.MARTS.DIM_CUSTOMER",
            }
        ],
        "elapsed_time": 25.0,
    },
)
w(
    "s1_dbt_rename",
    "dim_customer.sql",
    """{{ config(materialized='table') }}
with contacts as (
  select * from {{ source('hubspot', 'contacts') }}
)
select
    contact_id,
    lifecycle_stage,
    created_at
from contacts
""",
)
hdr = "table_name,column_name,data_type,is_nullable,captured_at\n"
w(
    "s1_dbt_rename",
    "information_schema_columns.csv",
    hdr
    + "".join(
        f"hubspot.contacts,{c},{t},YES,{d}\n"
        for d, cols in [
            (
                "2026-11-09T04:06:00Z",
                [("contact_id", "NUMBER"), ("lifecycle_stage", "VARCHAR"), ("created_at", "TIMESTAMP_NTZ")],
            ),
            (
                "2026-11-10T04:06:11Z",
                [
                    ("contact_id", "NUMBER"),
                    ("hs_lifecycle_stage", "VARCHAR"),
                    ("created_at", "TIMESTAMP_NTZ"),
                ],
            ),
        ]
        for c, t in cols
    ),
)

w(
    "s2_spark_memory",
    "spark_driver.log",
    """2026-10-21T02:10:03Z INFO SparkContext: Running Spark version 3.5.1 application=sessionize_clicks
2026-10-21T02:10:09Z INFO SparkEnv: spark.sql.autoBroadcastJoinThreshold=2147483648
2026-10-21T02:14:41Z WARN TaskSetManager: Lost task 12.0 in stage 7.0 (TID 412, ip-10-0-3-7.ec2.internal, executor 9): ExecutorLostFailure (executor 9 exited caused by one of the running tasks) Reason: Container killed by YARN for exceeding memory limits. 11.1 GB of 11 GB physical memory used. Consider boosting spark.executor.memoryOverhead.
2026-10-21T02:16:20Z ERROR TaskSetManager: Task 12 in stage 7.0 failed 4 times; aborting job
2026-10-21T02:16:21Z ERROR ApplicationMaster: User class threw exception: org.apache.spark.SparkException: Job aborted due to stage failure: Task 12 in stage 7.0 failed 4 times, most recent failure: ExecutorLostFailure Container killed by YARN for exceeding memory limits. 11.1 GB of 11 GB physical memory used.
""",
)
w(
    "s2_spark_memory",
    "airflow_task_instances.json",
    {
        "task_instances": [
            ti(
                "clickstream",
                "sessionize_clicks",
                f"2026-10-{d}T02:00:00+00:00",
                s,
                f"2026-10-{d}T02:10:00+00:00",
                f"2026-10-{d}T02:{e}:00+00:00",
            )
            for d, s, e in [
                ("18", "success", "31"),
                ("19", "success", "30"),
                ("20", "success", "32"),
                ("21", "failed", "16"),
            ]
        ]
    },
)
w(
    "s2_spark_memory",
    "git_log.txt",
    """commit 8f31c0a9d2b7e6f5a4b3c2d1e0f9a8b7c6d5e4f3
Author: Priya N <priya@example.com>
Date:   Tue Oct 20 15:42:10 2026 +0000

    sessionize: raise broadcast threshold to speed up campaign join

 conf/sessionize_clicks.conf | 2 +-
 1 file changed, 1 insertion(+), 1 deletion(-)

commit 11aa22bb33cc44dd55ee66ff77889900aabbccdd
Author: Tom R <tom@example.com>
Date:   Tue Oct 20 17:05:00 2026 +0000

    docs: update README for clickstream

 README.md | 4 ++--
 1 file changed, 2 insertions(+), 2 deletions(-)
""",
)
w(
    "s2_spark_memory",
    "sessionize_clicks.conf.before",
    "spark.executor.memory=9g\nspark.executor.memoryOverhead=2g\nspark.sql.autoBroadcastJoinThreshold=10485760\nspark.sql.shuffle.partitions=800\n",
)
w(
    "s2_spark_memory",
    "sessionize_clicks.conf.after",
    "spark.executor.memory=9g\nspark.executor.memoryOverhead=2g\nspark.sql.autoBroadcastJoinThreshold=2147483648\nspark.sql.shuffle.partitions=800\n",
)

w(
    "s3_access_removed",
    "bq_jobs.json",
    [
        {
            "kind": "bigquery#job",
            "id": "acme-prod:EU.job_ok",
            "jobReference": {"projectId": "acme-prod", "jobId": "job_ok", "location": "EU"},
            "user_email": "etl-runner@acme-prod.iam.gserviceaccount.com",
            "configuration": {
                "jobType": "QUERY",
                "labels": {"airflow-dag": "finance_close", "airflow-task": "build_ledger"},
                "query": {
                    "query": "SELECT * FROM `acme-prod.erp.gl_entries`",
                    "destinationTable": {
                        "projectId": "acme-prod",
                        "datasetId": "finance",
                        "tableId": "ledger",
                    },
                },
            },
            "status": {"state": "DONE"},
            "statistics": {
                "creationTime": "1793754000000",
                "startTime": "1793754001000",
                "endTime": "1793754060000",
                "query": {
                    "referencedTables": [
                        {"projectId": "acme-prod", "datasetId": "erp", "tableId": "gl_entries"}
                    ]
                },
            },
        },
        {
            "kind": "bigquery#job",
            "id": "acme-prod:EU.job_bad",
            "jobReference": {"projectId": "acme-prod", "jobId": "job_bad", "location": "EU"},
            "user_email": "etl-runner@acme-prod.iam.gserviceaccount.com",
            "configuration": {
                "jobType": "QUERY",
                "labels": {"airflow-dag": "finance_close", "airflow-task": "build_ledger"},
                "query": {
                    "query": "SELECT * FROM `acme-prod.erp.gl_entries`",
                    "destinationTable": {
                        "projectId": "acme-prod",
                        "datasetId": "finance",
                        "tableId": "ledger",
                    },
                },
            },
            "status": {
                "state": "DONE",
                "errorResult": {
                    "reason": "accessDenied",
                    "message": "Access Denied: Table acme-prod:erp.gl_entries: User does not have permission to query table acme-prod:erp.gl_entries, or perhaps it does not exist.",
                },
            },
            "statistics": {
                "creationTime": "1793840400000",
                "startTime": "1793840401000",
                "endTime": "1793840402000",
                "query": {
                    "referencedTables": [
                        {"projectId": "acme-prod", "datasetId": "erp", "tableId": "gl_entries"}
                    ]
                },
            },
        },
    ],
)
w(
    "s3_access_removed",
    "audit_logs.json",
    [
        {
            "protoPayload": {
                "@type": "type.googleapis.com/google.cloud.audit.AuditLog",
                "authenticationInfo": {"principalEmail": "terraform@acme-prod.iam.gserviceaccount.com"},
                "serviceName": "bigquery.googleapis.com",
                "methodName": "google.iam.v1.IAMPolicy.SetIamPolicy",
                "resourceName": "projects/acme-prod/datasets/erp",
                "serviceData": {
                    "policyDelta": {
                        "bindingDeltas": [
                            {
                                "action": "REMOVE",
                                "role": "roles/bigquery.dataViewer",
                                "member": "serviceAccount:etl-runner@acme-prod.iam.gserviceaccount.com",
                            }
                        ]
                    }
                },
            },
            "insertId": "x1",
            "resource": {
                "type": "bigquery_dataset",
                "labels": {"dataset_id": "erp", "project_id": "acme-prod"},
            },
            "timestamp": "2026-11-04T16:20:00Z",
            "severity": "NOTICE",
            "logName": "projects/acme-prod/logs/cloudaudit.googleapis.com%2Factivity",
        }
    ],
)

w(
    "s4_expired_certificate",
    "task.log",
    """[2026-09-14T06:00:02Z] INFO - Starting attempt 1 of 1 task=pull_rates dag=fx_rates
[2026-09-14T06:00:04Z] ERROR - Task failed with exception
requests.exceptions.SSLError: HTTPSConnectionPool(host='rates.bankpartner.example', port=443): Max retries exceeded with url: /v2/daily (Caused by SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired (_ssl.c:1006)')))
""",
)
w(
    "s4_expired_certificate",
    "airflow_task_instances.json",
    {
        "task_instances": [
            ti(
                "fx_rates",
                "pull_rates",
                f"2026-09-{d}T06:00:00+00:00",
                s,
                f"2026-09-{d}T06:00:02+00:00",
                f"2026-09-{d}T06:00:{e}+00:00",
            )
            for d, s, e in [("12", "success", "20"), ("13", "success", "21"), ("14", "failed", "04")]
        ]
    },
)
w(
    "s4_expired_certificate",
    "deployments.csv",
    "service,version,deployed_at,summary\nfx_rates,1.14.0,2026-09-14T05:56:00Z,add currency column to output\n",
)

w(
    "s5_filter_lost_rows",
    "row_counts.csv",
    "table,partition_date,row_count,measured_at\n"
    + "".join(
        f"mart.orders_daily,2026-08-{d:02d},{n},2026-08-{d + 1:02d}T05:30:00Z\n"
        for d, n in [
            (3, 10210),
            (4, 10355),
            (5, 10180),
            (6, 10422),
            (7, 10390),
            (8, 10277),
            (9, 10301),
            (10, 6120),
        ]
    ),
)
w(
    "s5_filter_lost_rows",
    "airflow_task_instances.json",
    {
        "task_instances": [
            ti(
                "orders",
                "build_orders_daily",
                f"2026-08-{d:02d}T05:00:00+00:00",
                "success",
                f"2026-08-{d:02d}T05:00:10+00:00",
                f"2026-08-{d:02d}T05:20:00+00:00",
            )
            for d in range(6, 12)
        ]
    },
)
w(
    "s5_filter_lost_rows",
    "git_log.txt",
    """commit 5d4c3b2a1908f7e6d5c4b3a291807f6e5d4c3b2a
Author: Lee K <lee@example.com>
Date:   Mon Aug 10 14:03:00 2026 +0000

    orders_daily: only count shipped orders

diff --git a/sql/orders_daily.sql b/sql/orders_daily.sql
--- a/sql/orders_daily.sql
+++ b/sql/orders_daily.sql
@@ -3,4 +3,4 @@
 from raw.orders
-where status in ('paid', 'shipped')
+where status = 'shipped'
 group by order_date
""",
)
w(
    "s5_filter_lost_rows",
    "orders_daily.sql",
    "insert into mart.orders_daily\nselect order_date, count(*) as n\nfrom raw.orders\nwhere status = 'shipped'\ngroup by order_date\n",
)

w(
    "s6_evicted_consumer",
    "consumer.log",
    "".join(
        f"2026-07-02T11:{m:02d}:00Z INFO enrich-events Committed offsets lag=1{m}\n" for m in range(0, 10)
    )
    + """2026-07-02T11:12:31Z WARN enrich-events Member consumer-3 sending LeaveGroup request due to consumer poll timeout has expired. This means the time between subsequent calls to poll() was longer than the configured max.poll.interval.ms
2026-07-02T11:12:32Z ERROR enrich-events org.apache.kafka.clients.consumer.CommitFailedException: Offset commit cannot be completed since the consumer is not part of an active group for auto partition assignment; it is likely that the consumer was kicked out of the group.
2026-07-02T11:20:00Z ERROR enrich-events consumer lag 184233 above threshold 10000
""",
)

w(
    "s7_business_days",
    "alert.json",
    {
        "alert": "table_stale",
        "resource": "finance.daily_settlements",
        "fired_at": "2026-06-14T09:00:00Z",
        "message": "finance.daily_settlements has not been updated for 48 hours",
    },
)
w(
    "s7_business_days",
    "airflow_task_instances.json",
    {
        "task_instances": [
            ti(
                "settlements",
                "load_settlements",
                f"2026-06-{d:02d}T07:00:00+00:00",
                "success",
                f"2026-06-{d:02d}T07:00:05+00:00",
                f"2026-06-{d:02d}T07:12:00+00:00",
            )
            for d in (1, 2, 3, 4, 5, 8, 9, 10, 11, 12)
        ]
    },
)
w(
    "s7_business_days",
    "README.md",
    "# Settlements\n\nThe bank sends a file on business days only. The DAG `settlements` runs on the schedule `0 7 * * 1-5` (Monday to Friday) and fills finance.daily_settlements.\n",
)

w(
    "s8_retry_wrote_twice",
    "airflow_task_instances.json",
    {
        "task_instances": [
            *[
                ti(
                    "billing",
                    "append_invoices",
                    f"2026-05-{d}T03:00:00+00:00",
                    "success",
                    f"2026-05-{d}T03:00:05+00:00",
                    f"2026-05-{d}T03:09:00+00:00",
                )
                for d in (18, 19, 20)
            ],
            ti(
                "billing",
                "append_invoices",
                "2026-05-21T03:00:00+00:00",
                "failed",
                "2026-05-21T03:00:05+00:00",
                "2026-05-21T03:09:30+00:00",
                1,
            ),
            ti(
                "billing",
                "append_invoices",
                "2026-05-21T03:00:00+00:00",
                "success",
                "2026-05-21T03:14:30+00:00",
                "2026-05-21T03:23:00+00:00",
                2,
            ),
        ]
    },
)
w(
    "s8_retry_wrote_twice",
    "task.log",
    """2026-05-21T03:00:05Z INFO append_invoices attempt 1 started
2026-05-21T03:09:12Z INFO append_invoices INSERT INTO billing.invoices committed 48110 rows
2026-05-21T03:09:30Z ERROR append_invoices attempt 1 failed: psycopg2.OperationalError: server closed the connection unexpectedly while updating audit table
2026-05-21T03:14:30Z INFO append_invoices attempt 2 started
2026-05-21T03:22:40Z INFO append_invoices INSERT INTO billing.invoices committed 48110 rows
2026-05-21T03:23:00Z INFO append_invoices attempt 2 succeeded
""",
)
w(
    "s8_retry_wrote_twice",
    "row_counts.csv",
    "table,partition_date,row_count,distinct_invoice_ids,measured_at\n"
    + "".join(
        f"billing.invoices,2026-05-{d},{n},{u},2026-05-{d}T04:00:00Z\n"
        for d, n, u in [
            (14, 47800, 47800),
            (15, 48020, 48020),
            (16, 47911, 47911),
            (17, 48102, 48102),
            (18, 47990, 47990),
            (19, 48055, 48055),
            (20, 48001, 48001),
            (21, 96220, 48110),
        ]
    ),
)

w(
    "s5_filter_lost_rows",
    "alert.json",
    {
        "alert": "row_count_low",
        "resource": "mart.orders_daily",
        "fired_at": "2026-08-11T05:30:00Z",
        "message": "mart.orders_daily row count is 40% lower than usual",
    },
)
w(
    "s8_retry_wrote_twice",
    "alert.json",
    {
        "alert": "row_count_high",
        "resource": "billing.invoices",
        "fired_at": "2026-05-21T04:00:00Z",
        "message": "billing.invoices has twice the usual number of rows",
    },
)


def want(**given: Any) -> dict[str, Any]:
    return {"verdict": "REAL", "grades": SURE, "classes": [], "why": [], "fix": []} | given


WANTED = {
    "s1_dbt_rename": want(
        first=["dim_customer", "dbt_run_dim_customer"],
        classes=["schema_contract"],
        why=["lifecycle_stage", "hs_lifecycle_stage"],
        fix=["lifecycle_stage"],
    ),
    "s2_spark_memory": want(
        first="sessionize_clicks",
        classes=["infra_config"],
        why=["memory", "autoBroadcastJoinThreshold"],
        fix=["autoBroadcastJoinThreshold"],
    ),
    "s3_access_removed": want(
        first="build_ledger",
        classes=["auth_permissions"],
        why=["bigquery.dataViewer", "etl-runner"],
        fix=["bigquery.dataViewer"],
        forbid=["identity of the failing operation is not named"],
    ),
    "s4_expired_certificate": want(
        first="pull_rates",
        classes=["auth_permissions"],
        why=["certificate"],
        fix=["certificate"],
        forbid=["1\\.14\\.0"],
    ),
    "s5_filter_lost_rows": want(
        first=["build_orders_daily", "mart.orders_daily"],
        classes=["sql_transformation", "data_quality"],
        why=["5d4c3b2a|orders_daily.sql|status"],
        fix=["orders_daily"],
        forbid=["input was already abnormal"],
    ),
    "s6_evicted_consumer": want(
        first=["consumer", "enrich-events"],
        grades=ANY,
        why=["CommitFailedException|poll"],
        fix=["poll|consumer|enrich-events"],
    ),
    "s7_business_days": want(verdict="FALSE_ALARM", first="any", grades=ANY, status=["none"]),
    "s8_retry_wrote_twice": want(
        first=["append_invoices", "billing.invoices"],
        classes=["data_quality", "data_pipeline"],
        why=["twice|more than once|attempt|retr"],
        fix=["append_invoices|billing.invoices"],
        forbid=["input was already abnormal"],
    ),
}
NAMES = ["dim_customer", "lifecycle_stage", "sessionize_clicks", "build_ledger", "gl_entries", "etl-runner"]
NAMES += ["pull_rates", "bankpartner", "orders_daily", "enrich-events", "load_settlements", "append_invoices"]


def write_suite(here: Path, cases: dict[str, tuple[dict[str, Any], dict[str, Any]]], known: list[str]) -> int:
    root = here / "folders"
    shutil.rmtree(root, ignore_errors=True)
    for label, (files, _) in cases.items():
        for name, body in files.items():
            target = root / label / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body if isinstance(body, str) else json.dumps(body, indent=1) + "\n")
    (here / "_identifiers.txt").write_text("\n".join(sorted(known)) + "\n")
    expected = here / "expected.json"
    if not expected.exists():
        expected.write_text(json.dumps({"cases": {k: a for k, (_, a) in cases.items()}}, indent=1) + "\n")
    return len(cases)


if __name__ == "__main__":
    print(write_suite(HERE, {k: (FILES[k], a) for k, a in WANTED.items()}, NAMES))
