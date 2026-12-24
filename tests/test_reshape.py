from typing import Any

import pytest

from tracer.ingest import reshape
from tracer.ingest.generic import value


def told(row: dict[str, Any]) -> list[dict[str, Any]]:
    return reshape.rows_as_told([row], value)


@pytest.mark.parametrize(
    "row",
    [
        {"at": "2026-12-16T01:00:00Z", "object": "svc", "field": "memory", "from": "8Gi", "to": "2Gi"},
        {"when": "2026-12-16T01:00:00Z", "resource": "svc", "property": "memory", "was": "8Gi", "is": "2Gi"},
        {
            "deployed_at": "2026-12-16T01:00:00Z",
            "service": "svc",
            "env_changes": [{"name": "memory", "before": "8Gi", "after": "2Gi"}],
        },
        {
            "deployed_at": "2026-12-16T01:00:00Z",
            "service": "svc",
            "config": {"memory": {"old": "8Gi", "new": "2Gi"}},
        },
    ],
)
def test_a_changed_setting_is_recognised_however_it_is_laid_out(row: dict[str, Any]) -> None:
    [found] = told(row)
    assert (found["setting"], found["previous_value"], found["new_value"]) == ("memory", "8Gi", "2Gi")


def test_a_dependency_is_not_taken_for_a_changed_setting() -> None:
    edge = {"from": "raw.a", "to": "mart.b"}
    assert told(edge) == [edge]


def test_a_run_may_call_its_work_a_name_but_an_outage_is_not_a_run() -> None:
    run = {"name": "nightly", "startedAt": "2026-12-16T01:00:00Z", "conclusion": "failure"}
    assert told(run)[0]["task"] == "nightly"
    outage = {"name": "Elevated errors", "started_at": "2026-12-16T01:00:00Z", "status": "investigating"}
    assert "task" not in told(outage)[0]


def test_an_event_in_layers_is_one_flat_event() -> None:
    event = {
        "event": {"at": "t", "data": {"title": "job failed", "service": {"summary": "load_x", "id": "P1"}}}
    }
    flat = reshape.flattened(event)
    assert (flat["at"], flat["title"], flat["service"]) == ("t", "job failed", "load_x")


def test_measurements_from_prometheus_and_cloud_monitoring() -> None:
    prometheus = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [{"metric": {"__name__": "row_count", "table": "t"}, "values": [[1797552000, "12"]]}],
        },
    }
    monitoring = {
        "timeSeries": [
            {
                "metric": {"type": "custom.googleapis.com/row_count", "labels": {}},
                "resource": {"labels": {"table_id": "t"}},
                "points": [{"interval": {"endTime": "2026-12-18T00:00:00Z"}, "value": {"int64Value": "12"}}],
            }
        ]
    }
    for data in (prometheus, monitoring):
        [row] = reshape.series(data)
        assert (row["asset"], row["metric"], str(row["value"])) == ("t", "row_count", "12")


def test_messages_between_people_are_told_apart_from_logs() -> None:
    talk = [{"ts": "1797661800.000100", "user": "U1", "text": "it is red"}]
    assert reshape.conversation(talk) == [("2026-12-19T06:30:00.000100Z", "it is red")]
    assert (
        reshape.conversation(
            [{"ts": "2026-12-16T01:00:00Z", "level": "ERROR", "user": "svc", "message": "x"}]
        )
        == []
    )


def test_the_files_of_a_pull_request_become_a_diff() -> None:
    row = {"title": "t", "files": [{"filename": "sql/a.sql", "patch": "@@ -1 +1 @@\n-select 1\n+select 2"}]}
    [(path, text)] = reshape.patches(row)
    assert path == "sql/a.sql" and text.startswith("--- a/sql/a.sql\n+++ b/sql/a.sql\n@@")


def test_a_status_page_names_its_provider() -> None:
    page = {"page": {"name": "Vendor"}, "incidents": [{"name": "Down", "started_at": "2026-12-16T01:00:00Z"}]}
    [row] = reshape.status_page(page)
    assert (row["service"], row["ended_at"]) == ("Vendor", None)
