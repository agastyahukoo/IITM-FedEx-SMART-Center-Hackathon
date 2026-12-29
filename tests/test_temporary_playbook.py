import asyncio
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for
from tracer.domain.reasoning import RecommendationStatus
from tracer.playbooks.registry import PlaybookError, PlaybookRegistry

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/fresh/bundles"
LABEL = "unfamiliar_lease"
LEASE = """id: coordination_lease
version: "1.0"
name: Coordination lease lost during commit
description: A task that holds a coordination lease fails while its inputs completed normally. Tests that upstream work finished and that the task itself failed for the batch.
failure_class: other
applies_to:
  resource_types: [task]
routing: [failed_task]
minimum_observations: [task_failed_for_batch]
first_comparison: Compare the failing run with the last healthy run of the same task.
mechanisms:
  - id: lease_lost_during_commit
    description: The task lost its coordination lease after its inputs were complete.
    expected_observations: [task_failed_for_batch, failure_after_successful_upstream]
    contradicting_observations: [publish_skipped_by_upstream_failure]
    confirming_checks: []
    disconfirming_checks: []
redirects: []
allowed_capabilities: [runs.list, runs.get]
fallback_checks: []
proposal:
  allowed_response_types: [collect_evidence, escalation]
  required_fields: []
  safety_conditions: []
"""


def playbook_dir(tmp: Path, text: str) -> Path:
    folder = tmp / "playbooks"
    shutil.copytree(ROOT / "playbooks", folder)
    (folder / "coordination_lease.yaml").write_text(text)
    return folder


@pytest.fixture(scope="module")
def packages(
    tmp_path_factory: pytest.TempPathFactory, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> dict[str, dict[str, Any]]:
    tmp = tmp_path_factory.mktemp("playbook")
    engines = Engines(migrator_engine, gateway_db, worker_db)
    result = {}
    for name, overrides in (
        ("stock", {}),
        ("with_lease", {"playbooks_dir": playbook_dir(tmp, LEASE)}),
    ):
        runner = Runner(engines, settings_for(BUNDLES, tmp / name, **overrides))
        result[name] = asyncio.run(runner.run(LABEL)).package
    return result


def lease(package: dict[str, Any]) -> list[dict[str, Any]]:
    return [h for h in package["investigation"]["hypotheses"] if h["source"] == "playbook:coordination_lease"]


def test_a_new_playbook_built_from_existing_facts_is_routed_without_graph_changes(
    packages: dict[str, dict[str, Any]],
) -> None:
    assert lease(packages["stock"]) == []
    found = lease(packages["with_lease"])
    assert [h["mechanism"] for h in found] == ["lease_lost_during_commit"]
    assert found[0]["status"] in {"supported", "unresolved", "rejected"}


def test_a_playbook_without_a_defining_fact_cannot_raise_certainty(
    packages: dict[str, dict[str, Any]],
) -> None:
    stock, extended = packages["stock"], packages["with_lease"]
    assert extended["observation"]["verdict"] == stock["observation"]["verdict"] == "REAL"
    assert extended["diagnosis"]["cause_grade"] != "High"
    advice = extended["recommendation"]
    assert advice["status"] != RecommendationStatus.proposed_not_applied.value
    assert advice["proposed_change"] is None and advice["before_after"] is None
    assert extended["diagnosis"]["initiating_event"] in (None, {}, [])


def test_a_mechanism_needing_a_new_observation_is_refused_until_a_fact_exists(tmp_path: Path) -> None:
    text = LEASE.replace("failure_after_successful_upstream]", "coordination_lease_expired]")
    with pytest.raises(PlaybookError, match="unknown observations"):
        PlaybookRegistry.load(playbook_dir(tmp_path, text))
