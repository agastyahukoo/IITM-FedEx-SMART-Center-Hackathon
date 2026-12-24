import json
from pathlib import Path
from typing import Any

import pytest

from tracer.ingest.convert import convert

RUNS = [
    {"job": "load_x", "status": "success", "start": "2026-12-15T02:00:00Z", "end": "2026-12-15T02:05:00Z"},
    {
        "job": "load_x",
        "status": "failed",
        "start": "2026-12-16T02:00:00Z",
        "end": "2026-12-16T02:01:00Z",
        "error": "boom in load_x.py",
    },
]


def bundle(tmp_path: Path, files: dict[str, Any]) -> Path:
    for name, body in files.items():
        path = tmp_path / "in" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body if isinstance(body, str) else json.dumps(body))
    convert(tmp_path / "in", tmp_path / "out")
    return tmp_path / "out"


def rows(out: Path, name: str) -> list[dict[str, Any]]:
    path = out / name
    if name.endswith(".jsonl"):
        return [json.loads(line) for line in path.read_text().splitlines()]
    found: list[dict[str, Any]] = next(iter(json.loads(path.read_text()).values()))
    return found


def pick(found: list[dict[str, Any]], *names: str) -> list[tuple[Any, ...]]:
    return [tuple(row.get(n) for n in names) for row in found]


def test_dbt_run_results(tmp_path: Path) -> None:
    results = {
        "metadata": {"dbt_version": "1.9.1", "generated_at": "2026-12-16T03:00:00Z"},
        "results": [
            {
                "unique_id": "model.shop.mart_x",
                "status": "error",
                "message": "Database Error: Unrecognized name: zip at [2:3]",
                "timing": [
                    {
                        "name": "execute",
                        "started_at": "2026-12-16T02:59:00Z",
                        "completed_at": "2026-12-16T02:59:30Z",
                    }
                ],
            }
        ],
    }
    [run] = rows(bundle(tmp_path, {"run_results.json": results}), "pipeline_runs.json")
    assert (run["task"], run["status"], run["started_at"]) == ("mart_x", "failed", "2026-12-16T02:59:00Z")
    assert "Unrecognized name: zip" in run["error"]


def test_airflow_task_log(tmp_path: Path) -> None:
    log = (
        "*** Reading local file: /logs/dag_id=nightly/run_id=scheduled__2026-12-16T00:00:00+00:00/task_id=load_x/attempt=2.log\n"
        "[2026-12-16T02:00:01.000+0000] {taskinstance.py:1157} INFO - Starting attempt 2 of 3\n"
        "[2026-12-16T02:00:09.000+0000] {taskinstance.py:1824} ERROR - Task failed with exception\n"
        "PermissionError: 403 denied for loader@acct.iam.gserviceaccount.com\n"
        "[2026-12-16T02:00:10.000+0000] {local_task_job.py:112} INFO - Task exited with return code 1\n"
    )
    [run] = rows(bundle(tmp_path, {"dag_id=nightly/task_id=load_x/attempt=2.log": log}), "pipeline_runs.json")
    assert (run["pipeline"], run["task"], run["status"], run["attempt"]) == ("nightly", "load_x", "failed", 2)
    assert "PermissionError" in run["error"]


def test_audit_log_policy_change(tmp_path: Path) -> None:
    entry = {
        "timestamp": "2026-12-15T20:00:00Z",
        "protoPayload": {
            "serviceName": "bigquery.googleapis.com",
            "methodName": "SetIamPolicy",
            "resourceName": "projects/acct/datasets/raw",
            "authenticationInfo": {"principalEmail": "someone@example.com"},
            "serviceData": {
                "policyDelta": {
                    "bindingDeltas": [
                        {
                            "action": "REMOVE",
                            "role": "roles/bigquery.dataViewer",
                            "member": "serviceAccount:loader@acct.iam.gserviceaccount.com",
                        }
                    ]
                }
            },
        },
    }
    out = bundle(tmp_path, {"audit.jsonl": json.dumps(entry), "runs.json": RUNS})
    changes = [d for d in rows(out, "deployments.json") if d["kind"] == "identity"]
    assert pick(changes, "change", "permission", "identity") == [
        ("removed", "roles/bigquery.dataViewer", "loader@acct.iam.gserviceaccount.com")
    ]


PATCH = """commit 4ac11d2
Author: A Person <a.person@example.com>
Date:   Tue Dec 15 18:00:00 2026 +0000

    smaller batches

diff --git a/jobs/load_x.py b/jobs/load_x.py
--- a/jobs/load_x.py
+++ b/jobs/load_x.py
@@ -1,2 +1,2 @@
 def go():
-    return 1
+    return 1 / 0
"""


def test_commit_with_patch_keeps_both_sides_and_no_author(tmp_path: Path) -> None:
    out = bundle(tmp_path, {"changes.patch": PATCH, "runs.json": RUNS})
    kept = {str(p.relative_to(out / "repo")): p.read_text() for p in (out / "repo").rglob("*.py")}
    assert any("return 1 / 0" in text for text in kept.values()) and any(
        "return 1\n" in t for t in kept.values()
    )
    everything = "".join(p.read_text() for p in out.rglob("*") if p.is_file())
    assert "a.person@example.com" not in everything and "A Person" not in everything


def test_terraform_plan(tmp_path: Path) -> None:
    plan = (
        "Terraform will perform the following actions:\n\n"
        "  # google_dataproc_cluster.load_x will be updated in-place\n"
        '  ~ resource "google_dataproc_cluster" "load_x" {\n      ~ num_workers = 8 -> 2\n    }\n\n'
        "Plan: 0 to add, 1 to change, 0 to destroy.\n"
    )
    out = bundle(tmp_path, {"plan.txt": plan, "runs.json": RUNS})
    assert pick(rows(out, "deployments.json"), "setting", "previous_value", "new_value") == [
        ("num_workers", "8", "2")
    ]


def test_openlineage_events(tmp_path: Path) -> None:
    event = {
        "eventType": "COMPLETE",
        "eventTime": "2026-12-16T02:01:00Z",
        "run": {"runId": "r1"},
        "job": {"namespace": "n", "name": "load_x"},
        "inputs": [{"namespace": "bigquery", "name": "raw.x"}],
        "outputs": [{"namespace": "bigquery", "name": "mart.x"}],
    }
    out = bundle(tmp_path, {"events.jsonl": json.dumps(event), "runs.json": RUNS})
    assert {("raw.x", "load_x"), ("load_x", "mart.x")} <= {
        (e["from"], e["to"]) for e in rows(out, "lineage.json")
    }


@pytest.mark.parametrize("mark", ["\t", ";", "|", ","])
def test_any_column_separator(tmp_path: Path, mark: str) -> None:
    lines = [["job", "status", "started_at", "ended_at", "error"]]
    lines += [[r["job"], r["status"], r["start"], r["end"], r.get("error", "")] for r in RUNS]
    out = bundle(tmp_path, {"runs.csv": "\n".join(mark.join(line) for line in lines)})
    assert pick(rows(out, "pipeline_runs.json"), "task", "status") == [
        ("load_x", "success"),
        ("load_x", "failed"),
    ]


def test_markdown_report_tables_are_evidence_and_prose_is_a_note(tmp_path: Path) -> None:
    text = (
        "# load_x is late\n\nSeen at 2026-12-16T03:00:00Z.\n\n## Runs\n\n"
        "| job | status | started | ended | error |\n|---|---|---|---|---|\n"
        "| load_x | failed | 2026-12-16T02:00:00Z | 2026-12-16T02:01:00Z | out of memory |\n"
    )
    out = bundle(tmp_path, {"report.md": text})
    assert pick(rows(out, "pipeline_runs.json"), "task", "status", "error") == [
        ("load_x", "failed", "out of memory")
    ]
    assert "load_x is late" in rows(out, "alerts.json")[-1]["message"]


def test_before_and_after_copies_show_the_change_without_inventing_its_time(tmp_path: Path) -> None:
    files = {
        "conf/before/load_x.yaml": "job: load_x\nmemory: 8Gi\n",
        "conf/after/load_x.yaml": "job: load_x\nmemory: 2Gi\n",
        "runs.json": RUNS,
    }
    [change] = rows(bundle(tmp_path, files), "deployments.json")
    assert (change["setting"], change["previous_value"], change["new_value"]) == ("memory", "8Gi", "2Gi")
    assert "not recorded" in change["time_basis"]


def test_a_pair_of_column_lists_is_a_schema_history(tmp_path: Path) -> None:
    files = {
        "raw_x_schema_before.json": [{"name": "zip", "type": "STRING"}],
        "raw_x_schema_after.json": [{"name": "postcode", "type": "STRING"}],
        "runs.json": RUNS,
    }
    found = rows(bundle(tmp_path, files), "schema_snapshots.json")
    by_time = sorted(found, key=lambda s: s["captured_at"])
    assert [s["columns"][0]["name"] for s in by_time] == ["zip", "postcode"]


def test_a_query_file_supplies_the_tables_it_reads(tmp_path: Path) -> None:
    sql = "with c as (select 1 as a) select * from {{ ref('stg_x') }} join raw.rates using (id) cross join c"
    out = bundle(tmp_path, {"sql/load_x.sql": sql, "runs.json": RUNS})
    assert {(e["from"], e["to"]) for e in rows(out, "lineage.json")} == {
        ("stg_x", "load_x"),
        ("raw.rates", "load_x"),
    }


def test_a_table_that_pairs_a_job_with_a_changed_resource_links_them(tmp_path: Path) -> None:
    files = {
        "runs.json": RUNS,
        "settings.csv": "time,service,setting,old_value,new_value\n2026-12-15T20:00:00Z,pool-a,slots,500,50\n",
        "pools.json": [{"pool": "pool-a", "member": "load_x"}],
    }
    [edge] = rows(bundle(tmp_path, files), "lineage.json")
    assert (edge["from"], edge["to"], edge["kind"]) == ("pool-a", "load_x", "control")


def test_a_code_folder_called_repo_is_read_like_any_other(tmp_path: Path) -> None:
    out = bundle(tmp_path, {"repo/jobs/load_x.py": "def go():\n    return 1 / 0\n", "runs.json": RUNS})
    failed = rows(out, "pipeline_runs.json")[-1]
    assert failed["code_file"] == {"repo": "provided", "path": "jobs/load_x.py"}
    assert (out / "repo/provided" / failed["code_revision"] / "jobs/load_x.py").is_file()
