import ast
import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from eval.inprocess import ROOT, own_database
from eval.lab import START, one
from testplatform.lab.__main__ import build
from testplatform.lab.faults import FAULTS
from tracer.common.settings import Settings
from tracer.gateway.adapters.bundle import asset_kind
from tracer.gateway.watch import Finding, grouped, look
from tracer.ingest.convert import convert
from tracer.worker.analysis.anomaly import detect
from tracer.worker.analysis.errors import read_error
from tracer.worker.analysis.match import mechanism_dimension

NOW = START + timedelta(hours=3)


def records(folder: Path, name: str) -> list[dict]:
    body = json.loads((folder / f"{name}.json").read_text())
    return next(iter(body.values()))


def test_the_platform_and_the_agent_know_nothing_of_each_other() -> None:
    lab = [ast.parse(p.read_text()) for p in (ROOT / "testplatform/lab").glob("*.py")]
    imported = {
        name
        for tree in lab
        for node in ast.walk(tree)
        for name in (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    }
    assert not {n for n in imported if n.split(".")[0] in {"tracer", "eval"}}
    assert not [p for p in (ROOT / "tracer").rglob("*.py") if "testplatform" in p.read_text()]


def test_a_healthy_platform_raises_nothing(tmp_path: Path) -> None:
    truth = build(tmp_path / "hub", 11, NOW, None, None)
    assert truth["should_raise_an_incident"] is False
    assert look(tmp_path / "hub", Settings(), NOW + timedelta(minutes=1)).groups == []


@pytest.mark.parametrize(
    ("fault", "component", "words"),
    [
        ("rename_field", "booking-api", "no such column: b.weight_g"),
        ("null_keys", "booking-api", "NOT NULL constraint failed"),
        ("provider_outage", "scan-events-api", "HTTP 503"),
        ("revoke_access", "raw_vehicles", "is prohibited"),
        ("locked_table", "build_parcels", "database is locked"),
        ("full_storage", "hub-warehouse", "database or disk is full"),
    ],
)
def test_errors_are_the_ones_the_platform_really_gave(
    tmp_path: Path, fault: str, component: str, words: str
) -> None:
    truth = build(tmp_path / "hub", 12, NOW, FAULTS[fault], component)
    failed = [r for r in records(tmp_path / "hub", "pipeline_runs") if r["status"] == "failed"]
    assert failed[0]["task"] == truth["first_failing_components"][0]
    assert words in failed[0]["error"]


def test_the_records_never_name_the_fault(tmp_path: Path) -> None:
    for number, fault in enumerate(FAULTS.values()):
        folder = tmp_path / f"hub{number}"
        build(folder, 13, NOW, fault, None)
        text = "".join(p.read_text() for p in folder.rglob("*") if p.is_file())
        assert fault.name not in text and fault.says not in text


@pytest.mark.parametrize(
    ("fault", "component", "mechanism", "status"),
    [
        ("revoke_access", "raw_bookings", "entitlement_missing_or_revoked", "proposed_not_applied"),
        ("paused_schedule", "hub_pipeline", "scheduled_run_stopped_by_change", "proposed_not_applied"),
        ("rename_field", "booking-api", "field_changed_at_source_reader_unchanged", "proposed_not_applied"),
        ("lower_limit", "build_parcels", "configuration_regression", "proposed_not_applied"),
    ],
)
def test_a_broken_part_is_noticed_and_explained(
    tmp_path: Path, fault: str, component: str, mechanism: str, status: str
) -> None:
    with own_database("tracer_lab_test") as engines:
        row = asyncio.run(one(tmp_path, engines, (fault, component, 21, ()), tmp_path / "out"))
    assert all(v is not False for v in row["checks"].values()), row
    assert row["found"]["mechanism"] == mechanism
    assert row["found"]["advice"] == status


@pytest.mark.parametrize(
    ("fault", "component", "grade", "words"),
    [
        ("lower_limit", "build_parcels", "High", "the failure names the setting max_query_steps"),
        ("revoke_access", "raw_scans", "High", "raw_scans"),
        ("provider_outage", "booking-api", "Medium", "503"),
        ("broken_query", "build_routes", "Medium", "its input raw_vehicles does not have"),
    ],
)
def test_the_grade_follows_what_ties_the_cause_to_the_failure(
    tmp_path: Path, fault: str, component: str, grade: str, words: str
) -> None:
    with own_database("tracer_lab_grades") as engines:
        row = asyncio.run(one(tmp_path, engines, (fault, component, 1400, ()), tmp_path / "out"))
    package = json.loads(next((tmp_path / "out").rglob("package.json")).read_text())
    assert row["checks"]["no_wrong_claim"] and row["checks"]["cause"]
    assert package["diagnosis"]["cause_grade"] == grade, package["diagnosis"]["grade_reasons"]
    assert words in package["diagnosis"]["root_cause_statement"]


def test_a_steady_series_does_not_alarm_over_a_few_percent() -> None:
    steady = [400.0, 401, 400, 399, 400, 402, 398, 400]
    assert detect(steady, 412, 10).flagged
    assert not detect(steady, 412, 10, least_share=0.05).flagged
    assert detect(steady, 330, 10, least_share=0.05).flagged


@pytest.mark.parametrize(
    ("text", "sign"),
    [
        ("DatabaseError: access to raw_bookings.parcel_id is prohibited", "permission"),
        ("PermissionError: [Errno 1] Operation not permitted", "permission"),
        ("IntegrityError: NOT NULL constraint failed: parcel_status.customer_ref", "null"),
    ],
)
def test_more_wordings_are_understood(text: str, sign: str) -> None:
    assert sign in read_error(text).signs


@pytest.mark.parametrize(
    "wording", ["max_query_steps=5", "maxQuerySteps is 5", "limit max-query-steps reached"]
)
def test_a_failure_that_names_the_changed_setting_is_tied_to_it(wording: str) -> None:
    found = mechanism_dimension("max_query_steps", "5", frozenset(), f"interrupted: {wording}")
    assert found.state == "compatible"
    assert mechanism_dimension("retries", "5", frozenset(), "retries").state != "compatible"


def test_words_a_catalogue_uses_for_an_asset() -> None:
    assert [asset_kind(w) for w in ("Materialized View", "file", "DAG", "report", "table", "satellite")] == [
        "table",
        "table",
        "pipeline",
        "dashboard",
        "table",
        "satellite",
    ]


def test_collected_service_logs_keep_one_record_per_line(tmp_path: Path) -> None:
    build(tmp_path / "hub", 14, NOW, FAULTS["provider_outage"], "booking-api")
    convert(tmp_path / "hub", tmp_path / "bundle", watching=True)
    lines = (tmp_path / "bundle/api_attempts.jsonl").read_text().splitlines()
    assert len(lines) > 50 and all("service" in json.loads(line) for line in lines)


def finding(rule: str, asset: str, minute: int, about: str = "") -> Finding:
    at = datetime(2026, 12, 14, 9, minute, tzinfo=UTC)
    return Finding(rule, asset, "task", at, asset, about=frozenset({about} if about else set()))


EDGES = [{"from": a, "to": b} for a, b in (("raw", "one"), ("raw", "two"), ("one", "x"), ("two", "y"))]


def test_two_failures_with_one_cause_are_one_incident() -> None:
    same = grouped([finding("task_failed", "one", 1, "id"), finding("task_failed", "two", 2, "id")], EDGES)
    apart = grouped([finding("task_failed", "one", 1, "id"), finding("task_failed", "two", 2, "sum")], EDGES)
    assert [[f.asset for f in g] for g in same] == [["one", "two"]]
    assert len(apart) == 2


def test_late_deliveries_join_only_when_nothing_else_explains_them() -> None:
    late = [finding("delivery_late", "x", 5, "09:00"), finding("delivery_late", "y", 5, "09:00")]
    assert len(grouped(late, EDGES)) == 1
    failures = [finding("task_failed", "one", 1, "a"), finding("task_failed", "two", 2, "b")]
    assert len(grouped([*late, *failures], EDGES)) == 2
