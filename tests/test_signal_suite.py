import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for
from eval.signals import build
from tests.helpers import ROOT

SUITE = ROOT / "eval/signals"
EXPECTED: dict[str, dict[str, dict[str, Any]]] = json.loads((SUITE / "expected.json").read_text())
CASES = [(folder, label) for folder, cases in EXPECTED.items() for label in cases]


@pytest.fixture(scope="module")
def packages(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    engines = Engines(migrator_engine, gateway_db, worker_db)
    found: dict[str, dict[str, Any]] = {}
    for folder in EXPECTED:
        runner = Runner(engines, settings_for(SUITE / folder, tmp_path_factory.mktemp(folder)))
        found |= {label: asyncio.run(runner.run(label)).package for label in EXPECTED[folder]}
    return found


def calculation(package: dict[str, Any]) -> dict[str, Any] | None:
    kinds = {"error_rate", "latency"}
    return next((d for d in package["evidence"]["derivations"] if d["kind"] in kinds), None)


def test_suite_folders_match_the_expectations() -> None:
    for folder, cases in EXPECTED.items():
        assert {p.name for p in (SUITE / folder).iterdir() if p.is_dir()} == set(cases)


@pytest.mark.parametrize(("folder", "label"), CASES)
def test_verdict_follows_the_alert(packages: dict[str, dict[str, Any]], folder: str, label: str) -> None:
    expected = EXPECTED[folder][label]
    observation = packages[label]["observation"]
    assert observation["verdict"] in expected["verdict"], observation["verdict_reason"]
    found = calculation(packages[label])
    if "metric" in expected:
        assert found is not None
        assert found["parameters"]["metric"] == expected["metric"]
        assert found["parameters"]["threshold"] == pytest.approx(expected["threshold"])
        assert found["parameters"]["basis"]["threshold"] == "alert"
        assert found["derivation_id"] in observation["verdict_reason"]
    if "access_denied" in expected:
        assert found is not None and found["result"]["access_denied"] == expected["access_denied"]


@pytest.mark.parametrize("label", [label for _, label in CASES])
def test_every_calculation_records_window_samples_and_threshold(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    found = calculation(packages[label])
    if found is None:
        return
    assert {"window_start", "window_end", "calls", "breached"} <= set(found["result"])
    assert found["parameters"]["threshold"] is not None
    assert found["inputs"]


def test_unfinished_runs_never_read_as_success(packages: dict[str, dict[str, Any]]) -> None:
    for label in ("task-running", "task-queued"):
        observation = packages[label]["observation"]
        assert observation["verdict"] == "INCONCLUSIVE"
        assert "succeeded" not in observation["verdict_reason"]


def test_committed_variants_match_the_builder(tmp_path: Path) -> None:
    build.main(tmp_path)
    committed = SUITE / "variants"
    files = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(committed) for p in committed.rglob("*") if p.is_file())
    assert all((tmp_path / f).read_text() == (committed / f).read_text() for f in files)
