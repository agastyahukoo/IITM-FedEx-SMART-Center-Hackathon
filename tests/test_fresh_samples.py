import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.claimcheck import against, unsupported
from eval.inprocess import Engines, Runner, settings_for
from tracer.gateway.adapters.bundle import load_mappings

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/fresh/bundles"
EXPECTED = json.loads((ROOT / "eval/fresh/expected.json").read_text())["cases"]
LABELS = [
    "sc_confirmed",
    "sc_confirmed_shuffled",
    "sc_alternative",
    "sc_insufficient",
    "sq_confirmed",
    "sq_insufficient",
    "unfamiliar_lease",
]

SECOND_HAND = ["ap_insufficient", "gc_insufficient", "if_insufficient"]


@pytest.fixture(scope="module")
def packages(
    tmp_path_factory: pytest.TempPathFactory, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> dict[str, dict[str, Any]]:
    runner = Runner(
        Engines(migrator_engine, gateway_db, worker_db),
        settings_for(BUNDLES, tmp_path_factory.mktemp("fresh")),
    )
    return {label: asyncio.run(runner.run(label)).package for label in [*LABELS, *SECOND_HAND]}


@pytest.mark.parametrize("label", LABELS)
def test_a_frozen_fresh_case_meets_its_expectation(packages: dict[str, dict[str, Any]], label: str) -> None:
    fields = against(packages[label], EXPECTED[label])
    assert [name for name, ok in fields.items() if not ok] == []
    assert unsupported(packages[label]) == []


def test_the_producer_is_found_upstream_of_a_healthy_loader(packages: dict[str, dict[str, Any]]) -> None:
    assert "ferro-dock-api" in json.dumps(packages["sc_confirmed"]["investigation"]["handles"])
    assert "ferro-dock-api" in packages["sc_confirmed"]["diagnosis"]["root_cause_statement"]


@pytest.mark.parametrize("label", SECOND_HAND)
def test_a_message_about_something_else_is_named_but_graded_low(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package = packages[label]
    fields = against(package, EXPECTED[label])
    assert [name for name, ok in fields.items() if not ok] == ["mechanism"]
    assert package["diagnosis"]["cause_grade"] == "Low"
    assert any("only the failing component says this" in r for r in package["diagnosis"]["grade_reasons"])
    assert package["recommendation"]["status"] == "withheld_pending_evidence"


def test_measured_duplicates_outrank_the_message_that_reports_them(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["sq_confirmed"]
    assert "37 duplicate keys" in package["diagnosis"]["root_cause_statement"]
    assert "must match at most one source row" in package["diagnosis"]["root_cause_statement"]
    assert package["diagnosis"]["cause_grade"] == "Medium"


def test_a_statement_that_cannot_be_parsed_is_never_blamed_on_the_data(
    packages: dict[str, dict[str, Any]],
) -> None:
    hypotheses = packages["sq_insufficient"]["investigation"]["hypotheses"]
    found = next(h for h in hypotheses if h["mechanism"] == "query_error_in_unchanged_code")
    assert found["status"] == "rejected" and "cannot be parsed" in found["closure_reason"]


def test_a_missing_mapping_folder_stops_instead_of_reading_less(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="source mappings not found"):
        load_mappings(tmp_path / "absent")
