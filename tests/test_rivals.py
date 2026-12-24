import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/repair/bundles"
Change = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
MEMORY = {
    "setting": "worker_memory_limit",
    "previous_value": "8Gi",
    "new_value": "2Gi",
    "summary": "worker sizing",
}
LOG_DECOY = {
    "deploy_id": "dep-4520",
    "target": "basalt_readings_chain",
    "kind": "config",
    "revision": "cfg-14",
    "previous_revision": "cfg-13",
    "deployed_at": "2026-12-14T08:55:00Z",
    "setting": "log_level_format",
    "previous_value": "plain",
    "new_value": "json",
    "summary": "log rendering",
}
GRANT_DECOY = {
    "deploy_id": "d-2",
    "target": "billing",
    "kind": "identity",
    "deployed_at": "2026-12-18T05:50:00Z",
    "identity": "marketing-exporter",
    "permission": "roles/storage.objectViewer",
    "resource": "marketing_archive",
    "change": "added",
    "summary": "archive visibility",
}
ASIA_DECOY = {
    "event_id": "hv-2299",
    "service": "zephyr-orders-producer",
    "region": "asia-south1",
    "started_at": "2026-12-14T09:00:00Z",
    "ended_at": None,
    "summary": "asia-south1 only",
}


def edit(folder: Path, name: str, key: str, change: Change) -> None:
    path = folder / name
    data = json.loads(path.read_text())
    data[key] = change(data[key])
    path.write_text(json.dumps(data))


def memory_change(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**i, **MEMORY} if i.get("deploy_id") == "dep-4510" else i for i in items]


def eu_incident(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**i, "region": "eu", "summary": "elevated error rates in eu"} for i in items]


def twin_memory_change(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    original = next(i for i in items if i.get("deploy_id") == "dep-4510")
    twin = {
        **original,
        "deploy_id": "dep-4511",
        "revision": "cfg-13b",
        "new_value": "3Gi",
        "previous_value": "8Gi",
    }
    return [*items, twin]


def steps(*changes: tuple[str, str, Change]) -> Callable[[Path], None]:
    def apply(folder: Path) -> None:
        for name, key, change in changes:
            edit(folder, name, key, change)

    return apply


def reverse(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list(reversed(items))


def run_as_loader(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**i, "identity": "billing-loader"} for i in items]


PLANS: dict[str, tuple[str, Callable[[Path], None]]] = {
    "memory_positive": ("cosmetic_change", steps(("deployments.json", "deployments", memory_change))),
    "memory_with_later_log_decoy": (
        "cosmetic_change",
        steps(
            ("deployments.json", "deployments", memory_change),
            ("deployments.json", "deployments", lambda d: [*d, LOG_DECOY]),
        ),
    ),
    "memory_with_later_log_decoy_reordered": (
        "cosmetic_change",
        steps(
            ("deployments.json", "deployments", memory_change),
            ("deployments.json", "deployments", lambda d: [*d, LOG_DECOY]),
            ("deployments.json", "deployments", reverse),
            ("pipeline_runs.json", "runs", reverse),
        ),
    ),
    "equal_time_changes": (
        "cosmetic_change",
        steps(
            ("deployments.json", "deployments", memory_change),
            ("deployments.json", "deployments", twin_memory_change),
        ),
    ),
    "equal_time_changes_reordered": (
        "cosmetic_change",
        steps(
            ("deployments.json", "deployments", memory_change),
            ("deployments.json", "deployments", twin_memory_change),
            ("deployments.json", "deployments", reverse),
        ),
    ),
    "eu_positive": ("cross_region", steps(("service_health.json", "events", eu_incident))),
    "eu_with_later_asia_decoy": (
        "cross_region",
        steps(
            ("service_health.json", "events", eu_incident),
            ("service_health.json", "events", lambda e: [*e, ASIA_DECOY]),
        ),
    ),
    "access_with_later_grant_decoy": (
        "access_control",
        steps(
            ("deployments.json", "deployments", lambda d: [*d, GRANT_DECOY]),
            ("pipeline_runs.json", "runs", run_as_loader),
        ),
    ),
    "access_with_later_grant_decoy_reordered": (
        "access_control",
        steps(
            ("deployments.json", "deployments", lambda d: [GRANT_DECOY, *d]),
            ("pipeline_runs.json", "runs", run_as_loader),
            ("pipeline_runs.json", "runs", reverse),
        ),
    ),
}
ORIGINALS = ["cosmetic_change", "cross_region", "unrelated_grant"]


@pytest.fixture(scope="module")
def packages(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("rivals") / "bundles"
    for case in ORIGINALS:
        shutil.copytree(BUNDLES / case, root / case)
    for name, (base, change) in PLANS.items():
        shutil.copytree(BUNDLES / base, root / name)
        change(root / name)
    runner = Runner(Engines(migrator_engine, gateway_db, worker_db), settings_for(root, root.parent / "runs"))
    return {label: asyncio.run(runner.run(label)).package for label in [*ORIGINALS, *PLANS]}


def hypothesis(package: dict[str, Any], mechanism: str) -> dict[str, Any]:
    return next(h for h in package["investigation"]["hypotheses"] if h["mechanism"] == mechanism)


def initiated(package: dict[str, Any]) -> list[str]:
    return [c["statement"] for c in package["diagnosis"]["claims"] if c["relation"] == "initiated"]


def test_a_cosmetic_setting_is_not_blamed_for_a_memory_failure(packages: dict[str, dict[str, Any]]) -> None:
    package = packages["cosmetic_change"]
    advice = package["recommendation"]
    assert package["diagnosis"]["leading_mechanism"] == "resource_limit_reached"
    assert "memory" in package["diagnosis"]["root_cause_statement"]
    assert "log_timestamp_format" not in package["diagnosis"]["root_cause_statement"]
    assert not initiated(package)
    config = hypothesis(package, "configuration_regression")
    assert config["status"] == "rejected" and "presentation" in config["closure_reason"]
    assert advice["response_type"] != "config_change"
    assert "iso8601" not in advice["description"] and "Set log_timestamp_format" not in advice["description"]


def test_a_memory_setting_change_is_the_matching_positive(packages: dict[str, dict[str, Any]]) -> None:
    package = packages["memory_positive"]
    assert package["diagnosis"]["leading_mechanism"] == "configuration_regression"
    assert "worker_memory_limit" in initiated(package)[0]
    advice = package["recommendation"]
    assert advice["status"] == "proposed_not_applied"
    assert advice["description"].startswith("Set worker_memory_limit on basalt_readings_chain back to 8Gi")


@pytest.mark.parametrize("label", ["memory_with_later_log_decoy", "memory_with_later_log_decoy_reordered"])
def test_a_later_cosmetic_decoy_does_not_displace_the_supported_change(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package, positive = packages[label], packages["memory_positive"]
    assert package["diagnosis"]["leading_mechanism"] == "configuration_regression"
    assert initiated(package) == initiated(positive)
    assert package["recommendation"]["description"] == positive["recommendation"]["description"]
    assert "log_level_format" not in package["recommendation"]["description"]


def test_equal_time_candidates_give_the_same_answer_in_any_order(packages: dict[str, dict[str, Any]]) -> None:
    first, second = packages["equal_time_changes"], packages["equal_time_changes_reordered"]
    assert first["diagnosis"]["leading_mechanism"] == second["diagnosis"]["leading_mechanism"]
    assert first["recommendation"]["description"] == second["recommendation"]["description"]
    assert first["diagnosis"]["cause_grade"] == second["diagnosis"]["cause_grade"]


def test_an_outage_in_another_region_is_not_the_cause(packages: dict[str, dict[str, Any]]) -> None:
    package = packages["cross_region"]
    assert package["observation"]["verdict"] == "REAL"
    assert package["diagnosis"]["leading_mechanism"] != "provider_incident"
    provider = hypothesis(package, "provider_incident")
    assert provider["status"] == "rejected" and "asia-south1" in provider["closure_reason"]
    assert package["recommendation"]["response_type"] != "escalation"
    assert "hv-2210" not in package["recommendation"]["description"]


@pytest.mark.parametrize("label", ["eu_positive", "eu_with_later_asia_decoy"])
def test_an_outage_in_the_same_region_is_escalated(packages: dict[str, dict[str, Any]], label: str) -> None:
    package = packages[label]
    assert package["diagnosis"]["leading_mechanism"] == "provider_incident"
    advice = package["recommendation"]
    assert advice["response_type"] == "escalation"
    assert "hv-2210" in advice["description"] and " in eu" in advice["description"]
    assert "hv-2299" not in advice["description"]


@pytest.mark.parametrize(
    "label", ["access_with_later_grant_decoy", "access_with_later_grant_decoy_reordered"]
)
def test_a_later_unrelated_grant_does_not_displace_the_matching_removal(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package = packages[label]
    (change,) = initiated(package)
    assert "d-1 removed roles/bigquery.dataViewer" in change
    advice = package["recommendation"]
    assert advice["status"] == "proposed_not_applied"
    assert "roles/bigquery.dataViewer" in advice["description"] and "marketing" not in advice["description"]


def test_reordering_records_does_not_change_the_cause(packages: dict[str, dict[str, Any]]) -> None:
    for a, b in [
        ("memory_with_later_log_decoy", "memory_with_later_log_decoy_reordered"),
        ("access_with_later_grant_decoy", "access_with_later_grant_decoy_reordered"),
    ]:
        left, right = packages[a]["diagnosis"], packages[b]["diagnosis"]
        assert left["leading_mechanism"] == right["leading_mechanism"]
        assert left["root_cause_statement"] == right["root_cause_statement"]
        assert left["cause_grade"] == right["cause_grade"]


def test_every_closure_has_a_logged_reason(packages: dict[str, dict[str, Any]]) -> None:
    for package in packages.values():
        for h in package["investigation"]["hypotheses"]:
            if h["status"] in {"rejected", "weakened", "unresolved"}:
                assert h["closure_reason"], h
