import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/repair/bundles"
EXPECTED = json.loads((ROOT / "eval/repair/expected.json").read_text())["bundles"]


def variant(root: Path, name: str, change: Any) -> None:
    target = root / name
    shutil.copytree(BUNDLES / "false_alert", target)
    alerts = json.loads((target / "alerts.json").read_text())
    metrics = json.loads((target / "metrics.json").read_text())
    change(alerts["alerts"][0], metrics["samples"])
    (target / "alerts.json").write_text(json.dumps(alerts))
    (target / "metrics.json").write_text(json.dumps(metrics))


def stale(alert: dict[str, Any], samples: list[dict[str, Any]]) -> None:
    alert["message"] = "Alert if row_count is below 50 rows"
    del samples[-5:]


def future(alert: dict[str, Any], samples: list[dict[str, Any]]) -> None:
    alert["message"] = "Alert if row_count is below 50 rows"
    for sample in samples:
        sample["sampled_at"] = sample["sampled_at"].replace("2026-12-18", "2026-12-19")


def wrong_batch(alert: dict[str, Any], samples: list[dict[str, Any]]) -> None:
    alert["batch"] = "2026-12-18T11:00:00Z"


def other_unit(alert: dict[str, Any], samples: list[dict[str, Any]]) -> None:
    alert["unit"] = "rows"
    for sample in samples:
        sample["unit"] = "megabytes"


VARIANTS = {"v_stale": stale, "v_future": future, "v_wrong_batch": wrong_batch, "v_other_unit": other_unit}


@pytest.fixture(scope="module")
def packages(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("repair")
    shutil.copytree(BUNDLES, root / "bundles")
    for name, change in VARIANTS.items():
        variant(root / "bundles", name, change)
    runner = Runner(
        Engines(migrator_engine, gateway_db, worker_db), settings_for(root / "bundles", root / "runs")
    )
    return {label: asyncio.run(runner.run(label)).package for label in [*EXPECTED, *VARIANTS]}


def derivation(package: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((d for d in package["evidence"]["derivations"] if d["kind"] == kind), None)


def record(package: dict[str, Any], evidence_id: str) -> dict[str, Any]:
    return next(r for r in package["evidence"]["records"] if r["evidence_id"] == evidence_id)


@pytest.mark.parametrize("label", sorted(EXPECTED))
def test_every_repair_bundle_reaches_its_expected_verdict(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    assert packages[label]["observation"]["verdict"] == EXPECTED[label]["expected_verdict"]


THRESHOLD_CASES = {
    "above_limit": (100, "above", 90, True),
    "false_alert": (100, "below", 50, False),
    "stable_breach": (100, "below", 120, True),
    "new_drop": (0, "below", 50, True),
    "equal_above": (100, "above", 100, False),
    "equal_at_least": (100, "at_least", 100, True),
    "equal_below": (100, "below", 100, False),
    "equal_at_most": (100, "at_most", 100, True),
    "structured_priority": (100, "above", 90, True),
}


@pytest.mark.parametrize("label", sorted(THRESHOLD_CASES))
def test_threshold_decisions_use_the_named_measure_batch_and_rule(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package = packages[label]
    observed, comparator, threshold, flagged = THRESHOLD_CASES[label]
    found = derivation(package, "metric_threshold")
    assert found is not None
    assert found["parameters"]["comparator"] == comparator and found["parameters"]["threshold"] == threshold
    assert found["result"]["observed"] == observed and found["result"]["flagged"] is flagged
    sample = record(package, found["result"]["sample"])
    assert sample["values"]["metric"] == "row_count" and sample["values"]["batch"] == "2026-12-18T10:00:00Z"
    assert sample["values"]["sampled_at"] <= package["identity"]["data_cutoff"]
    alert_ids = {r["evidence_id"] for r in package["evidence"]["records"] if r["capability"] == "alert.get"}
    assert alert_ids & set(found["inputs"])
    assert found["derivation_id"] in package["observation"]["verdict_reason"]


def test_the_structured_rule_conflict_is_visible_to_the_reviewer(packages: dict[str, dict[str, Any]]) -> None:
    gaps = packages["structured_priority"]["investigation"]["coverage_gaps"]
    assert any("message states below 50" in g and "above 90 was used" in g for g in gaps)


@pytest.mark.parametrize(
    ("label", "needle"),
    [
        ("missing_measure", "row_count of shipment_units"),
        ("wrong_metric", "row_count of shipment_units"),
        ("prior_batch_only", "2026-12-18T10:00:00Z batch"),
        ("after_cutoff", "2026-12-18T10:00:00Z batch"),
        ("unknown_comparator", "'mystery'"),
        ("v_stale", "current row_count observation"),
        ("v_future", "row_count of shipment_units"),
        ("v_wrong_batch", "2026-12-18T11:00:00Z batch"),
        ("v_other_unit", "in rows"),
    ],
)
def test_undecidable_alerts_stay_inconclusive_and_name_the_missing_evidence(
    packages: dict[str, dict[str, Any]], label: str, needle: str
) -> None:
    package = packages[label]
    assert package["observation"]["verdict"] == "INCONCLUSIVE"
    assert any(needle in g for g in package["investigation"]["coverage_gaps"])
    assert package["diagnosis"]["cause_grade"] == "Low"
    assert derivation(package, "metric_threshold") is None


def test_a_null_rate_history_is_never_scored_in_place_of_a_row_count(
    packages: dict[str, dict[str, Any]],
) -> None:
    for label in ("missing_measure", "wrong_metric"):
        kinds = {d["kind"] for d in packages[label]["evidence"]["derivations"]}
        assert "metric_anomaly" not in kinds and "modified_z" not in kinds


def test_every_repair_package_passes_the_independent_semantic_check(
    packages: dict[str, dict[str, Any]],
) -> None:
    from eval.semantic import semantic_issues

    assert {label: issues for label, p in packages.items() if (issues := semantic_issues(p))} == {}
