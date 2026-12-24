import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for
from tracer.exports.render import render_html, render_markdown

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/repair/bundles"


def consumers(change: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[Path], None]:
    def apply(folder: Path) -> None:
        path = folder / "consumers.json"
        data = json.loads(path.read_text())
        data["consumers"] = [
            change(c) if c["asset"] == "zephyr-finance-extract" else c for c in data["consumers"]
        ]
        path.write_text(json.dumps(data))

    return apply


PLANS: dict[str, Callable[[Path], None]] = {
    "extract_failed_after_batch": consumers(lambda c: {**c, "last_run_at": "2026-12-14T09:30:00Z"}),
    "extract_failed_after_batch_offset": consumers(
        lambda c: {**c, "last_run_at": "2026-12-14T15:00:00+05:30"}
    ),
    "extract_failed_just_before_batch_offset": consumers(
        lambda c: {**c, "last_run_at": "2026-12-14T14:29:00+05:30"}
    ),
    "extract_failed_without_time": consumers(lambda c: {k: v for k, v in c.items() if k != "last_run_at"}),
}


@pytest.fixture(scope="module")
def packages(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("impact") / "bundles"
    shutil.copytree(BUNDLES / "earlier_impact", root / "earlier_impact")
    for name, change in PLANS.items():
        shutil.copytree(BUNDLES / "earlier_impact", root / name)
        change(root / name)
    runner = Runner(Engines(migrator_engine, gateway_db, worker_db), settings_for(root, root.parent / "runs"))
    return {label: asyncio.run(runner.run(label)).package for label in ["earlier_impact", *PLANS]}


def impact(package: dict[str, Any], asset: str) -> dict[str, Any]:
    return next(
        c
        for c in package["diagnosis"]["claims"]
        if c["relation"] in {"affected", "at_risk"} and c["subject"] == asset
    )


def severity_assets(package: dict[str, Any]) -> dict[str, bool]:
    return {e["asset"]: e["confirmed"] for e in package["observation"]["severity"]["elements"]}


def test_a_previous_day_failure_is_not_confirmed_impact(packages: dict[str, dict[str, Any]]) -> None:
    package = packages["earlier_impact"]
    extract = impact(package, "zephyr-finance-extract")
    assert extract["relation"] == "at_risk"
    assert "before the affected batch" in extract["statement"]
    assert severity_assets(package)["zephyr-finance-extract"] is False
    assert impact(package, "zephyr-sales-dashboard")["relation"] == "affected"
    assert package["diagnosis"]["leading_mechanism"] == "field_changed_at_source_reader_unchanged"
    assert package["diagnosis"]["cause_grade"] == "High"


@pytest.mark.parametrize("label", ["extract_failed_after_batch", "extract_failed_after_batch_offset"])
def test_a_consumer_that_failed_after_the_batch_still_counts(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package = packages[label]
    extract = impact(package, "zephyr-finance-extract")
    assert extract["relation"] == "affected" and extract["status"] == "established"
    assert severity_assets(package)["zephyr-finance-extract"] is True


@pytest.mark.parametrize("label", ["extract_failed_just_before_batch_offset", "extract_failed_without_time"])
def test_a_failure_before_the_batch_or_without_a_time_is_only_a_risk(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package = packages[label]
    assert impact(package, "zephyr-finance-extract")["relation"] == "at_risk"
    assert severity_assets(package)["zephyr-finance-extract"] is False


def test_severity_is_recomputed_from_confirmed_impact(packages: dict[str, dict[str, Any]]) -> None:
    before, after = packages["earlier_impact"], packages["extract_failed_after_batch"]
    assert (
        "1 consumer(s) confirmed affected" in before["observation"]["severity"]["basis"]["downstream_spread"]
    )
    assert (
        "2 consumer(s) confirmed affected" in after["observation"]["severity"]["basis"]["downstream_spread"]
    )


def test_both_exports_carry_the_first_failure_and_impact_rationale(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["earlier_impact"]
    first = package["observation"]["locations"]["first_failing_component"]
    for document in (render_html(package), render_markdown(package)):
        assert first in document
        assert "before the affected batch" in document
        assert "zephyr-sales-dashboard" in document


def test_the_shared_rule_used_by_impact_and_the_validator() -> None:
    from datetime import UTC, datetime

    from tracer.worker.analysis.consumption import confirms, earlier_failure

    batch = datetime(2026, 12, 14, 9, tzinfo=UTC)
    assert confirms({"last_run_status": "failed", "last_run_at": "2026-12-14T09:00:00Z"}, batch)
    assert not confirms({"last_run_status": "failed", "last_run_at": "2026-12-13T10:01:00Z"}, batch)
    assert not confirms({"last_run_status": "success", "last_run_at": "2026-12-14T09:30:00Z"}, batch)
    assert not confirms({"last_run_status": "stale"}, batch)
    assert not confirms({"last_run_status": "failed", "last_run_at": "2026-12-14T09:30:00Z"}, None)
    assert earlier_failure({"last_run_status": "failed", "last_run_at": "2026-12-13T10:01:00Z"}, batch)
    assert earlier_failure({"last_run_status": "success"}, batch) is None
