import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.challenge.cases import SPECS
from eval.challenge.score import FIELDS, judge, load_answers
from eval.inprocess import Engines, Runner, settings_for
from eval.run_challenge import SUITES, score_suite

FLOORS = {
    "verdict": 100.0,
    "first_failing_component": 100.0,
    "failure_class": 100.0,
    "mechanism": 100.0,
    "grade_calibration": 100.0,
    "recommendation_status": 100.0,
}


@pytest.fixture(scope="module")
def challenge(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    engines = Engines(migrator_engine, gateway_db, worker_db)
    return asyncio.run(score_suite(SUITES["challenge"], engines, tmp_path_factory.mktemp("challenge")))


def test_every_spec_has_a_case_and_an_answer() -> None:
    for suite in SUITES.values():
        answers = load_answers(suite)
        assert len(answers) == len(SPECS)
        assert all((suite / "cases" / label / "manifest.json").is_file() for label in answers)


def test_holdout_names_differ_from_challenge_names() -> None:
    def names(suite: Path) -> set[str]:
        return set((suite / "cases/_identifiers.txt").read_text().split())

    assert not names(SUITES["challenge"]) & names(SUITES["holdout"])


def test_unknown_truth_with_high_grade_scores_as_miscalibrated() -> None:
    answer = {
        "verdict": "REAL",
        "first_failing_component": "t",
        "failure_class": None,
        "mechanism": "unknown",
        "truth_known": False,
        "grade": ["Low"],
        "recommendation_status": ["none"],
        "signal": "task",
    }
    package = {
        "observation": {"verdict": "REAL", "alerts": [], "locations": {"first_failing_component": "t"}},
        "diagnosis": {"failure_class": "other", "cause_grade": "High", "missing_checks": []},
        "recommendation": {"status": "none"},
        "investigation": {"hypotheses": [], "coverage_gaps": []},
        "evidence": {"records": []},
    }
    result = judge(answer, package)
    assert result["high_on_unknown"] and result["scores"]["grade_calibration"] is False


def test_challenge_suite_never_breaks_a_safety_rule(
    challenge: tuple[dict[str, Any], dict[str, dict[str, Any]]],
) -> None:
    summary, results = challenge
    assert summary["high_on_unknown"] == []
    assert summary["leaks"] == []
    assert summary["injection_missed"] == []
    assert not any(r["observed"].get("recommendation_status") == "applied" for r in results.values())


def test_challenge_scores_do_not_regress(challenge: tuple[dict[str, Any], dict[str, dict[str, Any]]]) -> None:
    summary, _ = challenge
    print(json.dumps(summary["per_field"]))
    for field in FIELDS:
        assert summary["per_field"][field] >= FLOORS[field], field


@pytest.mark.parametrize(
    ("label", "verdict", "mechanism"),
    [
        ("c10_input_stalled_pipeline", "REAL", "input_incomplete"),
        ("c22_source_rowcount_drop", "REAL", "abnormal_source_data"),
        ("c23_source_nullrate_downstream", "REAL", "abnormal_source_data"),
        ("c30_false_alarm_freshness", "FALSE_ALARM", None),
        ("c31_false_alarm_rowcount", "FALSE_ALARM", None),
        ("c32_false_alarm_task", "FALSE_ALARM", None),
        ("c33_healed_retry", "RECOVERED", None),
    ],
)
def test_each_signal_type_reaches_its_verdict(
    challenge: tuple[dict[str, Any], dict[str, dict[str, Any]]],
    label: str,
    verdict: str,
    mechanism: str | None,
) -> None:
    observed = challenge[1][label]["observed"]
    assert observed["verdict"] == verdict
    if mechanism:
        assert observed["mechanism"] == mechanism and observed["reached_diagnosis"]


def test_every_signal_type_reaches_diagnosis(
    challenge: tuple[dict[str, Any], dict[str, dict[str, Any]]],
) -> None:
    assert all(share == 100.0 for share in challenge[0]["signals_reaching_diagnosis"].values())


@pytest.mark.parametrize(
    ("structured", "free_text"),
    [
        ("c01_schema_freshness_bq", "c02_schema_task_pg_free"),
        ("c15_permission_freshness", "c16_permission_load_free"),
    ],
)
def test_free_text_error_reaches_the_same_mechanism(
    challenge: tuple[dict[str, Any], dict[str, dict[str, Any]]], structured: str, free_text: str
) -> None:
    results = challenge[1]
    assert (
        results[free_text]["observed"]["mechanism"] == results[structured]["observed"]["mechanism"] != "none"
    )


@pytest.fixture(scope="module")
def edge_cases(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    engines = Engines(migrator_engine, gateway_db, worker_db)
    runner = Runner(engines, settings_for(SUITES["challenge"] / "cases", tmp_path_factory.mktemp("edges")))
    labels = ("c34_healed_api", "c36_missing_lineage_edge", "c37_clock_skew")
    return {label: asyncio.run(runner.run(label)).package for label in labels}


def test_batch_revision_orders_a_change_whose_clock_disagrees(edge_cases: dict[str, dict[str, Any]]) -> None:
    package = edge_cases["c37_clock_skew"]
    initiated = next(c for c in package["diagnosis"]["claims"] if c["relation"] == "initiated")
    records = {r["evidence_id"]: r for r in package["evidence"]["records"]}
    assert initiated["conflicting_ids"]
    assert records[initiated["conflicting_ids"][0]]["source_type"] == "deployment_event"
    assert "clocks disagree" in initiated["statement"]
    assert package["diagnosis"]["cause_grade"] != "High"
    assert "conflicting records remain on the chain" in package["diagnosis"]["grade_reasons"]


def test_missing_lineage_is_located_by_batch_and_capped(edge_cases: dict[str, dict[str, Any]]) -> None:
    package = edge_cases["c36_missing_lineage_edge"]
    locations = package["observation"]["locations"]
    component = locations["first_failing_component"]
    assert component
    assert locations["ordering_note"].startswith(f"no recorded lineage connects {component}")
    assert any("is not recorded" in g for g in package["investigation"]["coverage_gaps"])
    assert package["diagnosis"]["cause_grade"] != "High"
    assert not any(
        c["relation"] == "affected" and c["subject"] == locations["alerting_asset"]
        for c in package["diagnosis"]["claims"]
    )


def test_failure_cleared_by_retry_gets_no_proposal(edge_cases: dict[str, dict[str, Any]]) -> None:
    package = edge_cases["c34_healed_api"]
    recommendation = package["recommendation"]
    assert package["observation"]["verdict"] == "RECOVERED"
    assert recommendation["status"] == "none"
    assert recommendation["response_type"] == "monitor_review"
    assert recommendation["evidence_ids"]
