import json
from pathlib import Path
from typing import Any

import pytest

from tracer.common.readings import timestamp
from tracer.ingest.convert import convert

ALERT = {
    "alert_id": "a",
    "fired_at": "2026-07-14T03:00:00Z",
    "rule": "task_failed",
    "resource": {"name": "LOAD_SALES", "type": "task"},
}
TASKS = """QUERY_ID,NAME,DATABASE_NAME,SCHEMA_NAME,STATE,ERROR_CODE,ERROR_MESSAGE,SCHEDULED_TIME,QUERY_START_TIME,COMPLETED_TIME,RUN_ID,ATTEMPT_NUMBER
q-1,LOAD_SALES,SHOP,SALES,SUCCEEDED,,,2026-07-13 02:00:00.000 +0000,2026-07-13 02:00:01.000 +0000,2026-07-13 02:05:00.000 +0000,1000,1
q-2,LOAD_SALES,SHOP,SALES,FAILED,000904,invalid identifier 'AMOUNT',2026-07-14 02:00:00.000 +0000,2026-07-14 02:00:01.000 +0000,2026-07-14 02:05:00.000 +0000,1001,2
,LOAD_SALES,SHOP,SALES,SCHEDULED,,,2026-07-15 02:00:00.000 +0000,,,1002,1
"""
QUERIES = """QUERY_ID,QUERY_TEXT,USER_NAME,EXECUTION_STATUS,ERROR_CODE,ERROR_MESSAGE,START_TIME,END_TIME
q-2,insert private_words,ANALYST_ONE,FAIL,000904,invalid identifier 'AMOUNT',2026-07-14 02:00:01.000 +0000,2026-07-14 02:05:00.000 +0000
q-9,select private_words,ANALYST_ONE,SUCCESS,,,2026-07-14 02:00:01.000 +0000,2026-07-14 02:05:00.000 +0000
"""
LINEAGE = [
    {
        "source_table_full_name": "main.raw.sales",
        "target_table_full_name": "main.shop.sales",
        "event_time": "2026-07-14T01:00:00Z",
        "created_by": "ANALYST_ONE",
    },
    {
        "source_table_full_name": "main.raw.sales",
        "target_table_full_name": None,
        "event_time": "2026-07-14T01:00:00Z",
    },
]


def built(tmp_path: Path, **files: str) -> tuple[Path, list[str]]:
    source = tmp_path / "source"
    source.mkdir()
    for name, body in files.items():
        (source / name.replace("__", ".")).write_text(body)
    out = tmp_path / "out"
    return out, convert(source, out, alert=ALERT)["import_notes"]


def test_snowflake_exports_become_runs_and_their_jobs(tmp_path: Path) -> None:
    out, notes = built(tmp_path, task_history__csv=TASKS, query_history__csv=QUERIES)
    runs = json.loads((out / "pipeline_runs.json").read_text())["runs"]
    assert [(r["run_id"], r["task"], r["status"], r["attempt"], r["warehouse_job_id"]) for r in runs] == [
        ("1000", "LOAD_SALES", "success", 1, "q-1"),
        ("1001", "LOAD_SALES", "failed", 2, "q-2"),
    ]
    assert runs[1]["error"] == "000904 invalid identifier 'AMOUNT'"
    assert runs[1]["started_at"] == "2026-07-14T02:00:01Z"
    [job] = json.loads((out / "warehouse_jobs.json").read_text())["jobs"]
    assert (job["job_id"], job["task"], job["state"], job["error"]["reason"]) == (
        "q-2",
        "LOAD_SALES",
        "FAILED",
        "000904",
    )
    kept = "".join(p.read_text() for p in out.rglob("*") if p.is_file())
    assert "private_words" not in kept and "ANALYST_ONE" not in kept
    assert any("1 task rows had not started" in n for n in notes)
    assert any("1 queries belong to no listed task" in n for n in notes)


def test_a_databricks_lineage_export_becomes_dependencies(tmp_path: Path) -> None:
    out, _ = built(tmp_path, table_lineage__json=json.dumps(LINEAGE))
    [edge] = json.loads((out / "lineage.json").read_text())["edges"]
    assert (edge["from"], edge["to"]) == ("main.raw.sales", "main.shop.sales")


@pytest.mark.parametrize(
    ("said", "read"),
    [
        ("2026-07-13 02:00:00.000 +0000", "2026-07-13T02:00:00Z"),
        ("2026-07-13 02:00:00.000 -0700", "2026-07-13T09:00:00Z"),
        ("2026-07-13 02:00:00 +05:30", "2026-07-12T20:30:00Z"),
        ("not a time +0000", None),
    ],
)
def test_a_spaced_offset_is_read(said: str, read: Any) -> None:
    assert timestamp(said) == read
