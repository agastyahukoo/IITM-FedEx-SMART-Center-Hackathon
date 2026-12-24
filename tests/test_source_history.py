import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for

ROOT = Path(__file__).resolve().parent.parent
CASE = ROOT / "eval/fresh/bundles/dq_confirmed"


def with_history(root: Path, name: str, earlier: int) -> None:
    target = root / name
    shutil.copytree(CASE, target)
    path = target / "batch_manifests.json"
    data = json.loads(path.read_text())
    first = data["manifests"][0]
    for hour in range(9 - earlier, 9):
        data["manifests"].insert(
            0,
            first
            | {
                "manifest_id": f"{first['manifest_id']}-h{hour:02d}",
                "batch": f"2026-11-03T{hour:02d}:00:00Z",
                "sealed_at": f"2026-11-03T{hour:02d}:00:40Z",
                "run_id": f"r-{hour:02d}00",
            },
        )
    path.write_text(json.dumps(data))
    manifest = json.loads((target / "manifest.json").read_text())
    manifest["bundle_id"] = name
    (target / "manifest.json").write_text(json.dumps(manifest))


@pytest.fixture(scope="module")
def packages(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("history") / "bundles"
    root.mkdir()
    with_history(root, "short_history", 0)
    with_history(root, "long_history", 4)
    runner = Runner(Engines(migrator_engine, gateway_db, worker_db), settings_for(root, root.parent / "runs"))
    return {label: asyncio.run(runner.run(label)).package for label in ("short_history", "long_history")}


def test_a_source_departure_with_enough_history_is_named_as_the_cause(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["long_history"]
    flagged = [
        d for d in package["evidence"]["derivations"] if d["kind"] == "modified_z" and d["result"]["flagged"]
    ]
    assert flagged
    assert package["diagnosis"]["leading_mechanism"] == "abnormal_source_data"
    assert package["diagnosis"]["cause_grade"] in {"Medium", "High"}
    assert package["review"]["decision_state"] == "awaiting_review"


def test_the_same_departure_with_too_little_history_is_not_named(packages: dict[str, dict[str, Any]]) -> None:
    package = packages["short_history"]
    assert package["diagnosis"]["leading_mechanism"] != "abnormal_source_data"
    assert any("comparable points" in gap for gap in package["investigation"]["coverage_gaps"])
    assert package["diagnosis"]["cause_grade"] in {"Low", "Weak", "Insufficient"}
