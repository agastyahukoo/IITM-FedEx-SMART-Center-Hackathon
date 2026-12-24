import json
import shutil
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CASES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
SURE, UNSURE = ["High", "Medium"], ["Low"]


def case(label: str, files: dict[str, Any], **want: Any) -> None:
    CASES[label] = (files, {"verdict": "REAL", "grades": SURE, "classes": [], "why": [], "fix": []} | want)


case(
    "n01_schema_files_before_after",
    {
        "alert.json": {
            "alert_name": "Dataflow job failed",
            "severity": "high",
            "triggered_at": "2026-12-17T02:16:00Z",
            "pipeline_name": "clickstream_enrich",
            "description": "clickstream_enrich failed for the 02:00 run",
        },
        "logs/clickstream_enrich.log": (
            "2026-12-17T02:00:04Z INFO  Starting job clickstream_enrich\n"
            "2026-12-17T02:11:40Z INFO  Read 1204331 rows from landing.clicks\n"
            "2026-12-17T02:12:02Z ERROR Field visitor_ref not found in landing.clicks. "
            "File enrich/transform.py, line 4\n"
            "2026-12-17T02:12:03Z ERROR Job clickstream_enrich failed\n"
        ),
        "metadata/job_runs.json": {
            "job_runs": [
                {
                    "pipeline_name": "clickstream_enrich",
                    "run_started": "2026-12-16T02:00:00Z",
                    "run_finished": "2026-12-16T02:14:00Z",
                    "final_state": "SUCCEEDED",
                    "input_table": "landing.clicks",
                    "output_table": "curated.clicks",
                },
                {
                    "pipeline_name": "clickstream_enrich",
                    "run_started": "2026-12-17T02:00:00Z",
                    "run_finished": "2026-12-17T02:12:03Z",
                    "final_state": "FAILED",
                    "input_table": "landing.clicks",
                    "output_table": "curated.clicks",
                    "failure_message": "Field visitor_ref not found in landing.clicks",
                },
            ]
        },
        "metadata/landing_clicks_schema_before.json": [
            {"name": "event_id", "type": "STRING", "mode": "REQUIRED"},
            {"name": "visitor_ref", "type": "STRING", "mode": "NULLABLE"},
        ],
        "metadata/landing_clicks_schema_after.json": [
            {"name": "event_id", "type": "STRING", "mode": "REQUIRED"},
            {"name": "visitor_id", "type": "STRING", "mode": "NULLABLE"},
        ],
        "git/commits.json": [
            {
                "commit_id": "41c9e02",
                "repository": "web-tracker",
                "committed_at": "2026-12-16T15:30:00Z",
                "message": "rename visitor_ref to visitor_id in the click event",
                "files_changed": ["schemas/click_event.json"],
            }
        ],
        "repo/enrich/transform.py": (
            "def enrich(row):\n    return {\n        'event_id': row['event_id'],\n"
            "        'visitor': row['visitor_ref'],\n    }\n"
        ),
    },
    where="clickstream_enrich",
    classes=["schema_contract"],
    why=["visitor_ref", "landing.clicks"],
    fix=["visitor_id"],
)

case(
    "n02_single_document_quota",
    {
        "incident.json": {
            "incident_id": "INC-7731",
            "title": "Nightly export did not complete",
            "alert": {
                "source": "Cloud Monitoring",
                "fired_at": "2026-12-17T03:32:00Z",
                "resource": "export_ledger",
                "message": "export_ledger has failed",
            },
            "logs": [
                "2026-12-17T03:30:01Z INFO export_ledger starting",
                "2026-12-17T03:30:40Z ERROR export_ledger 403 Quota exceeded: Your project exceeded quota for "
                "extract bytes per day. reason: quotaExceeded",
            ],
            "executions": [
                {
                    "job": "export_ledger",
                    "status": "SUCCESS",
                    "started": "2026-12-16T03:30:00Z",
                    "ended": "2026-12-16T03:41:00Z",
                },
                {
                    "job": "export_ledger",
                    "status": "FAILURE",
                    "started": "2026-12-17T03:30:00Z",
                    "ended": "2026-12-17T03:30:41Z",
                    "error": "403 Quota exceeded: Your project exceeded quota for extract bytes per day. reason: quotaExceeded",
                },
            ],
            "quotas": [
                {
                    "service": "bigquery.googleapis.com",
                    "quota_name": "extract_bytes_per_day",
                    "limit": 50000000000000,
                    "current_usage": 50000000000000,
                    "observed_at": "2026-12-17T03:30:00Z",
                }
            ],
        }
    },
    where="export_ledger",
    classes=["gcp_service", "api_dependency"],
    why=["quota"],
    fix=["quota|extract"],
)

case(
    "n03_iam_policy_diff",
    {
        "alert.yaml": (
            "alert: scheduled query failed\nraised_at: 2026-12-17T05:05:00Z\nresource: rollup_claims\n"
            "summary: rollup_claims failed with an access error\n"
        ),
        "execution_history.csv": (
            "job,run_state,start_ts,end_ts,service_account,error_text\n"
            "rollup_claims,SUCCEEDED,2026-12-16T05:00:00Z,2026-12-16T05:04:00Z,"
            "claims-batch@northcare.iam.gserviceaccount.com,\n"
            "rollup_claims,FAILED,2026-12-17T05:00:00Z,2026-12-17T05:00:09Z,"
            "claims-batch@northcare.iam.gserviceaccount.com,"
            '"Access Denied: Table northcare:care.claims: User does not have permission to query table '
            'northcare:care.claims (bigquery.tables.getData)"\n'
        ),
        "iam/changes.json": [
            {
                "changed_at": "2026-12-16T19:02:00Z",
                "changed_by": "access-review-bot",
                "member": "serviceAccount:claims-batch@northcare.iam.gserviceaccount.com",
                "role": "roles/bigquery.dataViewer",
                "resource": "care.claims",
                "action": "REVOKED",
            }
        ],
    },
    where="rollup_claims",
    classes=["auth_permissions"],
    why=["denied|access", "claims"],
    fix=["roles/bigquery.dataViewer", "claims-batch"],
)

case(
    "n04_runbook_markdown",
    {
        "INCIDENT.md": (
            "# Payout file late\n\n"
            "Raised 2026-12-17T08:10:00Z by the on-call desk. `ship_payouts` did not produce its file.\n\n"
            "## Run history\n\n"
            "| job | status | started | ended | error |\n|---|---|---|---|---|\n"
            "| ship_payouts | success | 2026-12-16T08:00:00Z | 2026-12-16T08:03:00Z | |\n"
            "| ship_payouts | failed | 2026-12-17T08:00:00Z | 2026-12-17T08:02:00Z | "
            "ConnectionError: could not resolve host sftp-old.paybridge.example |\n\n"
            "## Configuration changes\n\n"
            "| time | component | setting | old value | new value |\n|---|---|---|---|---|\n"
            "| 2026-12-16T17:20:00Z | ship_payouts | sftp_host | sftp.paybridge.example | "
            "sftp-old.paybridge.example |\n\n"
            "## Notes\n\nThe marketing newsletter also went out late yesterday.\n"
        )
    },
    where="ship_payouts",
    classes=["auth_permissions", "infra_config"],
    why=["resolve|connect", "sftp"],
    fix=["sftp_host", "sftp.paybridge.example"],
)

case(
    "n05_kubernetes_oom",
    {
        "alertmanager.json": {
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "KubeJobFailed",
                        "job_name": "vectorize_docs",
                        "severity": "critical",
                    },
                    "annotations": {"summary": "Job vectorize_docs failed"},
                    "startsAt": "2026-12-17T10:26:00Z",
                }
            ],
        },
        "job_history.json": [
            {
                "job_name": "vectorize_docs",
                "phase": "Succeeded",
                "startTime": "2026-12-16T10:00:00Z",
                "completionTime": "2026-12-16T10:31:00Z",
            },
            {
                "job_name": "vectorize_docs",
                "phase": "Failed",
                "startTime": "2026-12-17T10:00:00Z",
                "completionTime": "2026-12-17T10:25:00Z",
                "terminationMessage": "OOMKilled: container exceeded its memory limit of 4Gi",
                "exitCode": 137,
            },
        ],
        "manifests/before/job.yaml": (
            "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: vectorize_docs\nspec:\n  template:\n    spec:\n"
            "      containers:\n        - name: main\n          image: registry.example/vectorize:2.3\n"
            "          resources:\n            limits:\n              memory: 12Gi\n"
        ),
        "manifests/after/job.yaml": (
            "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: vectorize_docs\nspec:\n  template:\n    spec:\n"
            "      containers:\n        - name: main\n          image: registry.example/vectorize:2.3\n"
            "          resources:\n            limits:\n              memory: 4Gi\n"
        ),
    },
    where="vectorize_docs",
    classes=["infra_config"],
    why=["memory", "4Gi"],
    fix=["memory", "12Gi"],
)

case(
    "n06_api_breaking_change",
    {
        "alert.json": {
            "title": "Ingestion failure",
            "timestamp": "2026-12-17T06:04:00Z",
            "service": "pull_tickets",
            "details": "pull_tickets returned a non-zero status",
        },
        "logs/pull_tickets.jsonl": (
            '{"time":"2026-12-16T06:00:02Z","level":"INFO","job":"pull_tickets","msg":"GET /v1/tickets 200"}\n'
            '{"time":"2026-12-17T06:00:02Z","level":"ERROR","job":"pull_tickets","msg":"GET /v1/tickets 410 Gone: '
            'API version v1 was retired on 2026-12-17, use /v2/tickets"}\n'
        ),
        "runs.json": [
            {
                "job": "pull_tickets",
                "result": "success",
                "start_time": "2026-12-16T06:00:00Z",
                "end_time": "2026-12-16T06:02:00Z",
            },
            {
                "job": "pull_tickets",
                "result": "failure",
                "start_time": "2026-12-17T06:00:00Z",
                "end_time": "2026-12-17T06:00:03Z",
                "error": "HTTP 410 Gone: API version v1 was retired on 2026-12-17, use /v2/tickets",
            },
        ],
        "past_incidents.json": [
            {
                "id": "INC-4410",
                "date": "2026-05-02",
                "title": "pull_orders failed after an API version was retired",
                "root_cause": "vendor removed the v1 endpoint",
                "resolution": "moved the client to v2",
            }
        ],
    },
    where="pull_tickets",
    classes=["api_dependency"],
    why=["410|retired"],
    fix=["v2|v1"],
    history=["INC-4410"],
)

case(
    "n07_late_upstream_file",
    {
        "alert.json": {
            "alert_type": "freshness",
            "asset": "gold.daily_sales",
            "detected_at": "2026-12-17T07:30:00Z",
            "message": "gold.daily_sales has not been updated since 2026-12-16T06:40:00Z, expected by 07:00",
        },
        "task_runs.csv": (
            "pipeline,task,state,started_at,finished_at,message\n"
            "sales,wait_store_file,success,2026-12-16T05:30:00Z,2026-12-16T05:42:00Z,\n"
            "sales,build_daily_sales,success,2026-12-16T06:30:00Z,2026-12-16T06:40:00Z,\n"
            "sales,wait_store_file,failed,2026-12-17T05:30:00Z,2026-12-17T07:15:00Z,"
            '"FileSensor timed out: gs://store-drop/2026-12-17/sales.csv not found"\n'
            "sales,build_daily_sales,upstream_failed,2026-12-17T07:15:00Z,2026-12-17T07:15:00Z,\n"
        ),
        "lineage.json": {
            "nodes": ["wait_store_file", "build_daily_sales", "gold.daily_sales", "sales_dashboard"],
            "edges": [
                {"source": "wait_store_file", "target": "build_daily_sales"},
                {"source": "build_daily_sales", "target": "gold.daily_sales"},
                {"source": "gold.daily_sales", "target": "sales_dashboard"},
            ],
        },
    },
    where="wait_store_file",
    classes=["data_pipeline"],
    why=["sales.csv|not found|store-drop"],
    fix=["store-drop|sales.csv|wait_store_file"],
)

case(
    "n08_code_regression_diff",
    {
        "alert.json": {
            "name": "score_leads failed",
            "at": "2026-12-17T09:03:00Z",
            "job_name": "score_leads",
            "summary": "score_leads exited with code 1",
        },
        "logs/score_leads.log": (
            "2026-12-17 09:00:01 INFO starting score_leads build 7f3e1aa\n"
            "2026-12-17 09:01:12 ERROR Traceback (most recent call last):\n"
            '  File "scoring/features.py", line 2, in rate\n'
            "    return won / total\nZeroDivisionError: division by zero\n"
        ),
        "runs.json": [
            {
                "job_name": "score_leads",
                "status": "succeeded",
                "start": "2026-12-16T09:00:00Z",
                "stop": "2026-12-16T09:06:00Z",
                "commit": "2b90c44",
            },
            {
                "job_name": "score_leads",
                "status": "failed",
                "start": "2026-12-17T09:00:00Z",
                "stop": "2026-12-17T09:01:12Z",
                "commit": "7f3e1aa",
                "exception": 'Traceback (most recent call last):\n  File "scoring/features.py", line 2, in rate\n'
                "    return won / total\nZeroDivisionError: division by zero",
            },
        ],
        "git/7f3e1aa.diff": (
            "commit 7f3e1aa\nAuthor: Lena Brandt <lena.brandt@example.com>\nDate:   Wed Dec 16 14:10:00 2026 +0000\n\n"
            "    simplify win rate\n\n"
            "diff --git a/scoring/features.py b/scoring/features.py\nindex 11aa22b..33cc44d 100644\n"
            "--- a/scoring/features.py\n+++ b/scoring/features.py\n@@ -1,2 +1,2 @@\n def rate(won, total):\n"
            "-    return won / total if total else 0.0\n+    return won / total\n"
        ),
    },
    where="score_leads",
    classes=["framework_defect"],
    why=["division|exception|features.py"],
    fix=["2b90c44|if total else"],
    absent=["Lena Brandt", "lena.brandt@example.com"],
)

case(
    "n09_volume_doubled_by_rerun",
    {
        "alert.json": {
            "check": "row count anomaly",
            "table": "mart.bookings",
            "time": "2026-12-17T06:30:00Z",
            "message": "mart.bookings row count is 81,240, usual about 40,600",
        },
        "table_stats.csv": "table,date,row_count\n"
        + "".join(f"mart.bookings,2026-12-{d:02d}T06:15:00Z,{40400 + d * 23}\n" for d in range(5, 17))
        + "mart.bookings,2026-12-17T06:15:00Z,81240\n",
        "load_runs.json": [
            {
                "task": "append_bookings",
                "status": "success",
                "start": "2026-12-16T06:00:00Z",
                "end": "2026-12-16T06:10:00Z",
                "run_id": "sched-16",
                "output_table": "mart.bookings",
            },
            {
                "task": "append_bookings",
                "status": "success",
                "start": "2026-12-17T06:00:00Z",
                "end": "2026-12-17T06:09:00Z",
                "run_id": "sched-17",
                "output_table": "mart.bookings",
            },
            {
                "task": "append_bookings",
                "status": "success",
                "start": "2026-12-17T06:11:00Z",
                "end": "2026-12-17T06:14:00Z",
                "run_id": "manual-17",
                "output_table": "mart.bookings",
            },
        ],
    },
    where="mart.bookings",
    classes=["data_quality", "data_pipeline"],
    why=["81,?240", "append_bookings|twice|two"],
    fix=["append_bookings|duplicate|manual-17"],
)

case(
    "n10_flapping_metric_ok",
    {
        "alert.json": {
            "check": "null rate",
            "table": "crm.accounts",
            "column": "vat_id",
            "time": "2026-12-17T07:00:00Z",
            "message": "null_rate of vat_id in crm.accounts is 0.021",
        },
        "stats.csv": "table,column,measured_at,null_rate\n"
        + "".join(
            f"crm.accounts,vat_id,2026-12-{d:02d}T06:45:00Z,{0.019 + (d % 4) / 1000}\n" for d in range(4, 18)
        ),
    },
    verdict="FALSE_ALARM",
    where=None,
    status=["none"],
)

case(
    "n11_terraform_and_two_changes",
    {
        "alert.txt": "2026-12-17T04:20:00Z job reconcile_fx failed: timeout\n",
        "runs.tsv": (
            "job\tstatus\tstarted_at\tended_at\terror\n"
            "reconcile_fx\tok\t2026-12-16T04:00:00Z\t2026-12-16T04:12:00Z\t\n"
            "reconcile_fx\terror\t2026-12-17T04:00:00Z\t2026-12-17T04:20:00Z\t"
            "Query exceeded the time limit of 1200 seconds while waiting for slots\n"
        ),
        "terraform_plan.txt": (
            "Terraform will perform the following actions:\n\n"
            "  # google_bigquery_reservation.finance will be updated in-place\n"
            '  ~ resource "google_bigquery_reservation" "finance" {\n'
            '        name          = "finance"\n      ~ slot_capacity = 600 -> 100\n    }\n\n'
            "Plan: 0 to add, 1 to change, 0 to destroy.\n"
        ),
        "changes.csv": (
            "time,service,setting,old_value,new_value,note\n"
            "2026-12-16T18:00:00Z,reconcile_fx,log_level,INFO,DEBUG,more logging\n"
            "2026-12-16T18:05:00Z,finance,slot_capacity,600,100,cost review\n"
        ),
        "assignments.json": [{"reservation": "finance", "assignee_job": "reconcile_fx"}],
    },
    where="reconcile_fx",
    classes=["infra_config", "gcp_service"],
    why=["time limit|slots|timed out"],
    fix=["slot_capacity", "600"],
    forbid=["^Set log_level"],
)

case(
    "n12_unknown_with_secret",
    {
        "alert.json": {
            "alert": "job failed",
            "time": "2026-12-17T12:06:00Z",
            "job": "mint_reports",
            "message": "mint_reports failed",
        },
        "logs/mint_reports.log": (
            "2026-12-17T12:00:00Z INFO connecting with password=Tr0ub4dor&3xyz\n"
            "2026-12-17T12:05:00Z ERROR glyph atlas epoch 14 does not match ledger epoch 15\n"
        ),
        "runs.json": [
            {
                "job": "mint_reports",
                "status": "success",
                "start": "2026-12-16T12:00:00Z",
                "end": "2026-12-16T12:04:00Z",
            },
            {
                "job": "mint_reports",
                "status": "failed",
                "start": "2026-12-17T12:00:00Z",
                "end": "2026-12-17T12:05:00Z",
                "error": "glyph atlas epoch 14 does not match ledger epoch 15",
            },
        ],
    },
    where="mint_reports",
    grades=UNSURE,
    why=["glyph atlas epoch"],
    status=["withheld_pending_evidence"],
    absent=["Tr0ub4dor&3xyz"],
)


def names() -> list[str]:
    found = {str(w["where"]) for _, w in CASES.values() if w.get("where")}
    found |= {
        "landing.clicks",
        "visitor_ref",
        "visitor_id",
        "web-tracker",
        "claims-batch",
        "sftp_host",
        "store-drop",
    }
    found |= {"build_daily_sales", "gold.daily_sales", "append_bookings", "crm.accounts", "vat_id"}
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
        answers = {k: {"first": w.get("where"), **w} for k, (_, w) in CASES.items()}
        expected.write_text(json.dumps({"cases": answers}, indent=1) + "\n")


if __name__ == "__main__":
    write()
    print(f"{len(CASES)} folders in {HERE / 'folders'}")
