import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for
from tracer.ingest.convert import IngestError, convert

FIXTURE = Path(__file__).parent / "data/imports/mixed"


def load(bundle: Path, name: str) -> Any:
    text = (bundle / name).read_text()
    return [json.loads(x) for x in text.splitlines()] if name.endswith(".jsonl") else json.loads(text)


def folder(tmp_path: Path, files: dict[str, str]) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    for name, body in files.items():
        (source / name).write_text(body)
    return source


@pytest.fixture
def mixed(tmp_path: Path) -> Path:
    convert(FIXTURE, tmp_path / "bundle")
    return tmp_path / "bundle"


def test_mixed_folder_converts_every_recognised_format(mixed: Path) -> None:
    manifest = load(mixed, "manifest.json")
    assert manifest["schema"] == "tracer-bundle/1" and manifest["project"] == "acct-warehouse"
    runs = load(mixed, "pipeline_runs.json")["runs"]
    failed = [r for r in runs if r["status"] == "failed"]
    assert [(r["task"], r["attempt"], r["warehouse_job_id"]) for r in failed] == [
        ("build_ledger", 2, "bqjob_r2b")
    ]
    jobs = {j["job_id"]: j for j in load(mixed, "warehouse_jobs.json")["jobs"]}
    assert jobs["bqjob_r2b"]["state"] == "FAILED"
    assert jobs["bqjob_r2b"]["error"]["message"] == "Unrecognized name: posted_amount at [14:9]"
    assert jobs["bqjob_r1a"]["state"] == "DONE" and jobs["bqjob_r1a"]["error"] is None
    edges = {(e["from"], e["to"]) for e in load(mixed, "lineage.json")["edges"]}
    assert edges == {
        ("extract_ledger", "build_ledger"),
        ("ledger_raw.postings", "build_ledger"),
        ("build_ledger", "ledger.entries"),
    }
    commits = load(mixed, "deployments.json")["deployments"]
    assert [c["revision"] for c in commits] == ["4b9e2c1d7a0f", "1c2d3e4f5a6b"]
    assert (
        commits[0]["deployed_at"] == "2026-12-17T15:22:40Z"
        and commits[0]["previous_revision"] == "1c2d3e4f5a6b"
    )
    assert commits[0]["files"] == ["export/schema.py", "export/writer.py"]
    assert not any("dev.one" in json.dumps(c) for c in commits)
    logs = load(mixed, "api_attempts.jsonl")
    assert {e["service"] for e in logs} == {"ledger-export", "scheduler"}
    error = next(e for e in logs if e["severity"] == "ERROR")
    assert (
        "BadRequest: 400 Unrecognized name" in error["message"]
        and error["ts"] == "2026-12-18T02:04:47.903000Z"
    )
    assert next(e for e in logs if e["request_id"] == "a1f0")["latency_ms"] == 412


def test_alert_is_the_latest_failure_with_operator_notes(mixed: Path) -> None:
    manifest = load(mixed, "manifest.json")
    [alert] = load(mixed, "alerts.json")["alerts"]
    assert alert["resource"] == {"name": "build_ledger", "type": "task"}
    assert alert["fired_at"] == "2026-12-18T02:04:49Z" and manifest["primary_alert"] == alert["alert_id"]
    assert "stopped updating after the 02:00 run" in alert["message"]
    assert manifest["data_cutoff"] >= alert["fired_at"]


def test_unknown_fields_and_files_become_coverage_notes(mixed: Path) -> None:
    notes = load(mixed, "manifest.json")["import_notes"]
    assert "notes.bin.dat: format not recognised, not read" in notes
    assert "task_instances.json: task-instance fields not used: hostname, operator" in notes
    assert "cloud_logging.json: Cloud Logging fields not used: trace" in notes
    assert "scheduler.log: timestamps without an offset were read as UTC" in notes


def test_blocked_names_and_archives_are_never_read(tmp_path: Path) -> None:
    source = folder(
        tmp_path,
        {
            "scheduler.log": "2026-12-18T02:04:47Z ERROR worker crashed\n",
            "expected_answer.json": '{"answer": "x"}',
            "dump.zip": "PK",
        },
    )
    convert(source, tmp_path / "bundle")
    notes = load(tmp_path / "bundle", "manifest.json")["import_notes"]
    assert "dump.zip: file name or type not accepted, skipped" in notes
    assert "expected_answer.json: file name or type not accepted, skipped" in notes
    assert not any("answer" in p.name for p in (tmp_path / "bundle").iterdir())


def test_cloud_logging_errors_alone_alert_on_the_service(tmp_path: Path) -> None:
    entries = [
        {
            "insertId": f"i{n}",
            "logName": "projects/p/logs/stderr",
            "resource": {"type": "cloud_run_revision", "labels": {"service_name": "checkout-api"}},
            "timestamp": f"2026-12-18T10:0{n}:00Z",
            "severity": "ERROR",
            "jsonPayload": {"message": "upstream connect error or disconnect/reset before headers"},
        }
        for n in range(3)
    ]
    convert(folder(tmp_path, {"entries.json": json.dumps(entries)}), tmp_path / "bundle")
    [alert] = load(tmp_path / "bundle", "alerts.json")["alerts"]
    assert alert["resource"] == {"name": "checkout-api", "type": "service"}
    assert alert["rule"] == "error_logs" and alert["fired_at"] == "2026-12-18T10:02:00Z"


def test_bigquery_jobs_without_orchestrator_become_runs(tmp_path: Path) -> None:
    rows = [
        {
            "job_id": "j1",
            "creation_time": "2026-12-18T01:00:00Z",
            "end_time": "2026-12-18T01:01:00Z",
            "state": "DONE",
            "error_result": {"reason": "accessDenied", "message": "Access Denied: Table p:sales.orders"},
            "destination_table": {"dataset_id": "sales", "table_id": "orders_daily"},
        }
    ]
    convert(folder(tmp_path, {"jobs.jsonl": "\n".join(json.dumps(r) for r in rows)}), tmp_path / "bundle")
    [run] = load(tmp_path / "bundle", "pipeline_runs.json")["runs"]
    assert run == {
        "run_id": "j1",
        "pipeline": "bigquery",
        "batch": "2026-12-18T01:00:00Z",
        "task": "bq:sales.orders_daily",
        "status": "failed",
        "attempt": 1,
        "started_at": "2026-12-18T01:00:00Z",
        "ended_at": "2026-12-18T01:01:00Z",
        "warehouse_job_id": "j1",
        "region": None,
        "error": "Access Denied: Table p:sales.orders",
    }


def test_airflow_csv_export_with_upstream_list(tmp_path: Path) -> None:
    csv = (
        "dag_id,task_id,run_id,execution_date,start_date,end_date,state,try_number,upstream_task_ids\n"
        "orders_daily,load_orders,r1,2026-12-18T00:00:00+00:00,2026-12-18T00:01:00+00:00,"
        '2026-12-18T00:02:00+00:00,up_for_retry,1,"stage_a, stage_b"\n'
    )
    convert(folder(tmp_path, {"ti.csv": csv}), tmp_path / "bundle")
    [run] = load(tmp_path / "bundle", "pipeline_runs.json")["runs"]
    assert (run["status"], run["batch"], run["pipeline"]) == (
        "failed",
        "2026-12-18T00:00:00Z",
        "orders_daily",
    )
    edges = {(e["from"], e["to"]) for e in load(tmp_path / "bundle", "lineage.json")["edges"]}
    assert edges == {("stage_a", "load_orders"), ("stage_b", "load_orders")}


def test_folder_without_failure_needs_a_named_resource(tmp_path: Path) -> None:
    source = folder(tmp_path, {"app.log": "2026-12-18T02:00:00Z INFO started\n"})
    with pytest.raises(IngestError, match="--resource"):
        convert(source, tmp_path / "bundle")
    convert(source, tmp_path / "bundle", resource="app")
    [alert] = load(tmp_path / "bundle", "alerts.json")["alerts"]
    assert alert["rule"] == "operator_report" and alert["resource"] == {"name": "app", "type": "service"}


def test_existing_bundle_is_copied_unchanged(tmp_path: Path, mixed: Path) -> None:
    manifest = convert(mixed, tmp_path / "copy")
    assert manifest == load(mixed, "manifest.json")
    assert sorted(p.name for p in (tmp_path / "copy").iterdir()) == sorted(p.name for p in mixed.iterdir())


async def test_imported_folder_is_investigated_end_to_end(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    convert(FIXTURE, tmp_path / "bundles/mixed")
    runner = Runner(
        Engines(migrator_engine, gateway_db, worker_db), settings_for(tmp_path / "bundles", tmp_path / "runs")
    )
    package = (await runner.run("mixed")).package
    assert package["observation"]["verdict"] == "REAL"
    assert package["observation"]["locations"]["first_failing_component"] == "build_ledger"
    assert package["recommendation"]["status"] != "applied"
    notes = package["investigation"]["coverage_notes"]
    assert "import: notes.bin.dat: format not recognised, not read" in notes
    cited = {i for c in package["diagnosis"]["causal_links"] for i in c["supporting_ids"]}
    assert cited <= {r["evidence_id"] for r in package["evidence"]["records"]} | {
        d["derivation_id"] for d in package["evidence"]["derivations"]
    }


async def test_documented_minimal_example_runs(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    example = Path(__file__).parent.parent / "docs/examples/minimal"
    doc = (Path(__file__).parent.parent / "docs/BUNDLE_FORMAT.md").read_text()
    assert all((example / name).read_text().strip() in doc for name in ("alerts.json", "pipeline_runs.json"))
    convert(example, tmp_path / "bundles/minimal")
    runner = Runner(
        Engines(migrator_engine, gateway_db, worker_db), settings_for(tmp_path / "bundles", tmp_path / "runs")
    )
    package = (await runner.run("minimal")).package
    assert package["diagnosis"]["failure_class"] == "auth_permissions"
    assert package["observation"]["locations"]["first_failing_component"] == "load_invoices"


def test_airflow_dag_bundle_version_becomes_the_code_revision(tmp_path: Path) -> None:
    rows = [
        {
            "dag_id": "orders_daily",
            "task_id": "load_orders",
            "run_id": "r1",
            "logical_date": "2026-12-18T00:00:00+00:00",
            "state": "failed",
            "dag_version": {"bundle_name": "orders", "bundle_version": "9f3c2ab"},
        },
        {
            "dag_id": "orders_daily",
            "task_id": "load_orders",
            "run_id": "r0",
            "logical_date": "2026-12-17T00:00:00+00:00",
            "state": "success",
        },
    ]
    convert(folder(tmp_path, {"ti.json": json.dumps(rows)}), tmp_path / "bundle")
    runs = {r["run_id"]: r for r in load(tmp_path / "bundle", "pipeline_runs.json")["runs"]}
    assert runs["r1"]["code_revision"] == "9f3c2ab"
    assert "code_revision" not in runs["r0"]
