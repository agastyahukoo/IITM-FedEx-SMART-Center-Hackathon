import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.claimcheck import unsupported
from eval.inprocess import Engines, Runner, settings_for
from eval.validate import gaps_are_stated
from tracer.ingest.convert import convert
from tracer.worker.analysis.errors import read_error

CASES = Path(__file__).resolve().parents[1] / "eval/challenge/cases"


@pytest.fixture(scope="module")
def engines(migrator_engine: Engine, gateway_db: Engine, worker_db: Engine) -> Engines:
    return Engines(migrator_engine, gateway_db, worker_db)


def imported(at: Path, files: dict[str, Any]) -> dict[str, Any]:
    for name, body in files.items():
        (at / "raw" / name).parent.mkdir(parents=True, exist_ok=True)
        (at / "raw" / name).write_text(body if isinstance(body, str) else json.dumps(body))
    convert(at / "raw", at / "bundles" / "kit")
    return {p.name: json.loads(p.read_text()) for p in (at / "bundles" / "kit").glob("*.json")}


def diagnosed(engines: Engines, at: Path, files: dict[str, Any]) -> dict[str, Any]:
    imported(at, files)
    package = asyncio.run(Runner(engines, settings_for(at / "bundles", at / "runs")).run("kit")).package
    assert unsupported(package) == [] and gaps_are_stated(at, package) == []
    return package


def alert(**fields: Any) -> dict[str, Any]:
    return {"alert_name": "Check failed", "triggered_at": "2026-12-18T06:15:00Z"} | fields


def runs(task: str, days: tuple[int, ...] = (16, 17, 18), clock: str = "06:00", **last: Any) -> list[Any]:
    rows: list[dict[str, Any]] = [
        {
            "task": task,
            "start": f"2026-12-{d}T{clock}:00Z",
            "end": f"2026-12-{d}T{clock[:3]}04:00Z",
            "status": "success",
        }
        for d in days
    ]
    rows[-1] |= last
    return rows


def test_a_run_in_two_exports_is_kept_once(tmp_path: Path) -> None:
    files = {
        "alert.json": alert(task="pack_boxes"),
        "runs.json": runs("pack_boxes", status="failed"),
        "again.csv": "task,started_at,ended_at,status,error\n"
        "pack_boxes,2026-12-18T06:00:20Z,2026-12-18T06:04:00Z,failed,Connection refused\n",
    }
    kept = imported(tmp_path, files)["pipeline_runs.json"]["runs"]
    failed = [r for r in kept if r["status"] == "failed"]
    assert len(failed) == 1 and failed[0]["error"] == "Connection refused"


def test_runs_without_a_start_are_not_taken_for_the_same_run(tmp_path: Path) -> None:
    files = {
        "alert.json": alert(task="pack_boxes"),
        "runs.csv": "task,started_at,ended_at,status\npack_boxes,,2026-12-18T06:04:00Z,failed\n",
        "again.csv": "task,started_at,ended_at,status\npack_boxes,,2026-12-17T06:04:00Z,failed\n",
        "third.csv": "task,started_at,ended_at,status\npack_boxes,2026-12-18T06:00:00Z,,failed\n",
    }
    assert "pipeline_runs.json" in imported(tmp_path, files)


def test_day_dated_measurements_are_tied_to_the_run_that_wrote_them(tmp_path: Path) -> None:
    files = {
        "alert.json": alert(table="shop.boxes", metric="row_count"),
        "counts.csv": "table,batch_date,row_count\nshop.boxes,2026-12-16,10\nshop.boxes,2026-12-17,20\n",
        "runs.json": runs("pack_boxes"),
        "lineage.csv": "source,target\npack_boxes,shop.boxes\n",
    }
    bundle = imported(tmp_path, files)
    assert [s["sampled_at"] for s in bundle["metrics.json"]["samples"]] == [
        "2026-12-17T06:04:00Z",
        "2026-12-18T06:04:00Z",
    ]
    assert bundle["pipeline_runs.json"]["runs"][-1]["batch"] == "2026-12-17T00:00:00Z"


def test_measurements_with_a_time_of_day_stay_as_they_are(tmp_path: Path) -> None:
    files = {
        "alert.json": alert(table="shop.boxes", metric="row_count"),
        "counts.csv": "table,measured_at,row_count\nshop.boxes,2026-12-17T06:30:00Z,20\n",
        "runs.json": runs("pack_boxes"),
    }
    [sample] = imported(tmp_path, files)["metrics.json"]["samples"]
    assert sample["sampled_at"] == "2026-12-17T06:30:00Z"


def test_a_library_that_moved_is_not_the_version_of_the_job(tmp_path: Path) -> None:
    files = {
        "alert.json": alert(task="rank_boxes"),
        "runs.json": runs(
            "rank_boxes", status="failed", error="ImportError: cannot import name 'x' from 'shapely'"
        ),
        "deploys.csv": "deployed_at,target,kind,package,from_version,to_version\n"
        "2026-12-17T08:00:00Z,rank_boxes,dependency,shapely,1.8.5,2.0.0\n",
    }
    [change] = imported(tmp_path, files)["deployments.json"]["deployments"]
    assert (change["setting"], change["previous_value"], change["new_value"]) == ("shapely", "1.8.5", "2.0.0")
    assert change["revision"] is None


def test_the_library_the_error_names_is_the_one_to_pin(engines: Engines, tmp_path: Path) -> None:
    trace = 'Traceback (most recent call last):\n  File "/app/rank.py", line 3, in <module>\n'
    files = {
        "alert.json": alert(task="rank_boxes"),
        "runs.json": runs(
            "rank_boxes",
            status="failed",
            error=trace + "AttributeError: module 'shapely' has no attribute 'ops'",
        ),
        "deploys.csv": "deployed_at,target,kind,package,from_version,to_version\n"
        "2026-12-17T08:00:00Z,rank_boxes,dependency,shapely,1.8.5,2.0.0\n"
        "2026-12-17T09:00:00Z,rank_boxes,dependency,tabulate,0.8.0,0.9.0\n",
    }
    package = diagnosed(engines, tmp_path, files)
    assert "shapely" in package["diagnosis"]["root_cause_statement"]
    assert package["recommendation"]["description"].startswith("Pin shapely for rank_boxes back to 1.8.5")


def test_a_paused_job_that_never_ran_is_explained_by_the_change(engines: Engines, tmp_path: Path) -> None:
    files = {
        "alert.json": alert(table="shop.boxes", description="shop.boxes was not refreshed"),
        "runs.json": runs("pack_boxes", days=(13, 14, 15, 16), clock="02:00"),
        "lineage.csv": "source,target\npack_boxes,shop.boxes\n",
        "changes.json": [
            {
                "changed_at": "2026-12-16T15:00:00Z",
                "target": "pack_boxes",
                "field": "paused",
                "old": False,
                "new": True,
            }
        ],
    }
    package = diagnosed(engines, tmp_path, files)
    assert package["diagnosis"]["leading_mechanism"] == "scheduled_run_stopped_by_change"
    assert "set paused on pack_boxes from false to true" in package["diagnosis"]["root_cause_statement"]
    assert "Set paused on pack_boxes back to false" in package["recommendation"]["description"]


def test_a_commit_is_suspected_but_never_called_a_deployment(engines: Engines, tmp_path: Path) -> None:
    values = [(d, 500 + d % 3, 90 + d % 2) for d in range(8, 17)] + [(17, 310, 90)]
    files = {
        "alert.json": alert(table="shop.box_value", metric="total_value"),
        "metrics.csv": "table,date,metric,value\n"
        + "".join(
            f"shop.box_value,2026-12-{d:02d},total_value,{v}\nshop.boxes,2026-12-{d:02d},row_count,{n}\n"
            for d, v, n in values
        ),
        "commits.txt": "commit 1f2e3d4c5b\nAuthor: a <a@b.example>\nDate:   Thu Dec 17 16:40:00 2026 +0000\n\n"
        "    Skip empty boxes\n\ndiff --git a/sql/value_boxes.sql b/sql/value_boxes.sql\n"
        "--- a/sql/value_boxes.sql\n+++ b/sql/value_boxes.sql\n@@ -1,2 +1,3 @@\n"
        " SELECT day, SUM(v) AS total\n FROM shop.boxes\n+WHERE v > 10\n",
        "runs.json": runs("value_boxes"),
        "lineage.csv": "source,target\nshop.boxes,value_boxes\nvalue_boxes,shop.box_value\n",
    }
    package = diagnosed(engines, tmp_path, files)
    diagnosis = package["diagnosis"]
    assert diagnosis["leading_mechanism"] == "commit_altered_output" and diagnosis["cause_grade"] == "Medium"
    assert "deployed" not in diagnosis["root_cause_statement"]
    assert "Commit 1f2e3d4c5b" in diagnosis["root_cause_statement"]
    advice = package["recommendation"]
    assert advice["status"] == "withheld_pending_evidence" and advice["proposed_change"] is None
    assert "no record says which revision ran" in advice["withheld_reason"]
    assert "sql/value_boxes.sql" in advice["description"]


def test_columns_that_do_not_fit_point_to_the_service_released_before(
    engines: Engines, tmp_path: Path
) -> None:
    files = {
        "alert.json": alert(task="load_boxes"),
        "error.txt": "2026-12-18T06:01:00Z ERROR load_boxes: Provided Schema does not match Table p:shop.boxes. "
        "Field depth has changed type from FLOAT to STRING\n",
        "runs.json": runs("load_boxes", status="failed"),
        "releases.json": [
            {
                "service": "box-scanner",
                "version": "2.0",
                "previous_version": "1.9",
                "deployed_at": "2026-12-17T12:00:00Z",
                "notes": "Send depths with a unit",
            }
        ],
    }
    package = diagnosed(engines, tmp_path, files)
    assert package["diagnosis"]["failure_class"] == "schema_contract"
    assert "send depth as FLOAT again" in package["recommendation"]["description"]
    asked = " ".join(package["diagnosis"]["open_questions"])
    assert "box-scanner" in asked and "it is not confirmed because no record shows" in asked


def test_an_alert_on_a_pipeline_reads_what_feeds_its_failed_task(engines: Engines, tmp_path: Path) -> None:
    files = {
        "alert.json": alert(dag_id="evening"),
        "task_instances.json": [
            {
                "dag_id": "evening",
                "task_id": "sum_boxes",
                "logical_date": f"2026-12-{d - 1}",
                "start_date": f"2026-12-{d}T06:00:00Z",
                "end_date": f"2026-12-{d}T06:02:00Z",
                "state": "failed" if d == 18 else "success",
            }
            for d in (16, 17, 18)
        ],
        "deliveries.json": [
            {"dataset": "drop.boxes", "batch_date": f"2026-12-{d}", "expected_files": 8, "received_files": n}
            for d, n in [(15, 8), (16, 8), (17, 3)]
        ],
        "lineage.json": {"edges": [["drop.boxes", "sum_boxes"], ["sum_boxes", "shop.box_sums"]]},
    }
    package = diagnosed(engines, tmp_path, files)
    assert package["observation"]["locations"]["first_failing_component"] == "sum_boxes"
    assert "drop.boxes" in package["diagnosis"]["root_cause_statement"]


@pytest.mark.parametrize(
    ("message", "symptom"),
    [
        ("Provided Schema does not match Table p:d.t. Cannot add fields (field: a)", "shape"),
        (
            "Provided Schema does not match Table p:d.t. Field a has changed mode from REQUIRED to NULLABLE",
            "shape",
        ),
        ("Schema being registered is incompatible with an earlier schema for subject a", "shape"),
        ("Too many columns: expected 12 column(s) but got 13 column(s)", "shape"),
        ("Provided Schema does not match Table p:d.t, see row 3: null value", "shape"),
        ("StatusCode.UNAVAILABLE: 503 The service is currently unavailable.", "unavailable"),
        ("Exceeded rate limits: too many concurrent queries for this project", "quota"),
        ("canceling statement due to statement timeout", "time_limit"),
        ("Task exited with return code Negsignal.SIGKILL", "worker_lost"),
        ("Not found: Dataset p:d was not found in location US", "missing_object"),
        ("duplicate key value violates unique constraint", "duplicate"),
    ],
)
def test_common_messages_are_recognised(message: str, symptom: str) -> None:
    assert symptom in read_error(message).symptoms


@pytest.mark.parametrize("message", ["The schema was updated yesterday", "all columns match", "job finished"])
def test_ordinary_sentences_carry_no_symptom(message: str) -> None:
    assert read_error(message).symptoms == frozenset()


def test_code_kept_under_its_revision_can_be_compared(engines: Engines, tmp_path: Path) -> None:
    rows = runs("sum_boxes", status="failed", error="Syntax error: Unexpected keyword GROUP at [3:1]")
    for row, revision in zip(rows, ("r7", "r7", "r8"), strict=True):
        row["code_revision"] = revision
    files = {
        "alert.json": alert(task="sum_boxes"),
        "runs.json": rows,
        "src/r7/models/sum_boxes.sql": "SELECT day, COUNT(*) AS n\nFROM shop.boxes\nGROUP BY day\n",
        "src/r8/models/sum_boxes.sql": "SELECT day, COUNT(*) AS n,\nFROM shop.boxes WHERE\nGROUP BY day\n",
        "releases.json": [
            {
                "service": "sum_boxes",
                "version": "r8",
                "previous_version": "r7",
                "deployed_at": "2026-12-17T12:00:00Z",
            }
        ],
    }
    package = diagnosed(engines, tmp_path, files)
    assert package["diagnosis"]["leading_mechanism"] == "query_change_introduced_failure"
    assert "+FROM shop.boxes\n" in package["recommendation"]["proposed_change"]["diff"]


def test_a_run_that_waits_for_a_missing_batch_names_it_and_says_what_would_confirm_it(
    engines: Engines, tmp_path: Path
) -> None:
    settings = settings_for(CASES, tmp_path / "runs")
    package = asyncio.run(Runner(engines, settings).run("c10_input_stalled_pipeline")).package
    diagnosis = package["diagnosis"]
    assert (
        "juniper_raw_cargo has no record of the 2026-11-21T09:00:00Z batch"
        in diagnosis["root_cause_statement"]
    )
    assert diagnosis["cause_grade"] == "Medium" and gaps_are_stated(tmp_path, package) == []
    assert "let juniper_cargo_dag run" in package["recommendation"]["description"]
