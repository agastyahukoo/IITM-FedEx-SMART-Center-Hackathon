from copy import deepcopy

import pytest
from sqlalchemy import text

from tests.fakes import ScriptedModelClient
from tests.repair_kit import Lab
from tests.test_tracer_review import example


@pytest.mark.parametrize("field,foreign", [("project", "remote-project"), ("environment", "staging")])
@pytest.mark.parametrize("foreign_first", [True, False])
def test_mixed_source_rows_stay_out_of_investigation(
    lab: Lab, field: str, foreign: str, foreign_first: bool
) -> None:
    label = f"scope-{field}-{foreign_first}"
    files = example(label)
    scope = files["manifest.json"]
    runs = files["pipeline_runs.json"]["runs"]
    for row in runs:
        row[field] = scope[field]
    failing = next(row for row in runs if row["status"] == "failed")
    outside = deepcopy(failing)
    outside.update({field: foreign, "error": "foreign scope confidential marker", "backfill": True})
    unknown = {**outside, field: "unknown", "error": "unknown scope confidential marker"}
    missing = {**outside, "error": "ambiguous scope confidential marker"}
    missing.pop(field)
    index = runs.index(failing) + (0 if foreign_first else 1)
    runs[index:index] = [outside, unknown, missing]
    seen = lab.investigate(files, label, ScriptedModelClient(unavailable=True))
    assert seen.verdict == "REAL"
    assert seen.advice["proposed_change"] is not None
    assert all(record["values"][field] == scope[field] for record in seen.records("task_run"))
    assert all("scope confidential marker" not in value for value in seen.surfaces.values())
    assert "scope excluded" in seen.surfaces["trace.ndjson"]


def test_explicit_scope_aliases_resolve_to_mounted_scope(lab: Lab) -> None:
    files = example("scope-aliases")
    for row in files["pipeline_runs.json"]["runs"]:
        row["environment"] = "PROD"
        row["project"] = "orders-project-alias"
    seen = lab.investigate(
        files,
        "scope-aliases",
        gateway={
            "environment_aliases": {"prod": "production"},
            "project_aliases": {"orders-project-alias": files["manifest.json"]["project"]},
        },
    )
    assert seen.verdict == "REAL"
    assert seen.advice["proposed_change"] is not None
    assert all(row["values"]["environment"] == "production" for row in seen.records("task_run"))


def test_missing_in_scope_attempt_retains_alert_and_gap(lab: Lab) -> None:
    files = example("scope-gap")
    for row in files["pipeline_runs.json"]["runs"]:
        if row["batch"].endswith("09:00:00Z"):
            row["environment"] = "staging"
    seen = lab.investigate(files, "scope-gap")
    assert seen.verdict in {"REAL", "INCONCLUSIVE"}
    assert seen.advice["proposed_change"] is None
    assert "scope excluded" in seen.surfaces["trace.ndjson"]
    assert not any(row["values"].get("environment") == "staging" for row in seen.records("task_run"))


def test_review_history_is_scoped_before_ranking(lab: Lab) -> None:
    files = example("scope-history")
    scope = files["manifest.json"]
    task = next(row["task"] for row in files["pipeline_runs.json"]["runs"] if row["status"] == "failed")
    with lab.engines.migrator.begin() as connection:
        for ident, project, environment in [
            ("history-current-scope", scope["project"], scope["environment"]),
            ("history-foreign-project", "foreign-project", scope["environment"]),
            ("history-foreign-environment", scope["project"], "staging"),
        ]:
            connection.execute(
                text("insert into incidents (incident_id, project_scope, environment) values (:i, :p, :e)"),
                {"i": ident, "p": project, "e": environment},
            )
            connection.execute(
                text(
                    "insert into past_incidents (incident_id, closed_at, summary, body)"
                    " values (:i, '2026-12-01T00:00:00Z',"
                    " jsonb_build_object('root_cause', cast(:task as text), 'failure_class', 'schema_contract'), :task)"
                ),
                {"i": ident, "task": task},
            )
    seen = lab.investigate(files, "scope-history")
    assert {hint["incident_id"] for hint in seen.package["investigation"]["history_hints"]} == {
        "history-current-scope",
    }
    assert all("history-foreign" not in content for content in seen.surfaces.values())
