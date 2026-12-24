import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import ROOT, Engines, Runner, settings_for
from tracer.gateway.adapters.bundle import load_mappings
from tracer.gateway.adapters.tidy import tidy
from tracer.ingest.opening import decoded, opened
from tracer.worker import graph

MAPPING = load_mappings(ROOT / "config/source_mappings")["tracer-bundle/1"]
SOURCES = {s["name"]: s for s in MAPPING.sources}


def read(source: str, row: dict[str, Any]) -> tuple[Any, list[str]]:
    return tidy(SOURCES[source], row, MAPPING.shapes, "row 0")


def test_a_value_of_the_wrong_kind_is_left_out_and_the_rest_is_kept() -> None:
    clean, notes = read(
        "batch_manifests",
        {
            "asset": "t",
            "batch": "2026-12-16T00:00:00Z",
            "partitions_arrived": "many",
            "partitions_expected": "24",
        },
    )
    assert clean == {"asset": "t", "batch": "2026-12-16T00:00:00Z", "partitions_expected": 24}
    assert notes == ["row 0: partitions_arrived is not a number and was left out"]


@pytest.mark.parametrize("value", [1e30, float("nan"), float("inf"), True, [1], {}, ""])
def test_numbers_that_cannot_be_written_the_same_everywhere_are_left_out(value: Any) -> None:
    clean, _ = read(
        "policies", {"asset": "t", "policy_id": "p", "cadence_minutes": 60, "grace_minutes": value}
    )
    assert "grace_minutes" not in clean


def test_a_record_without_what_its_source_needs_is_not_used() -> None:
    clean, notes = read("lineage", {"from": "a", "to": None, "kind": "data"})
    assert clean is None and "to is missing or unreadable" in notes[-1]


def test_a_stand_in_is_named() -> None:
    clean, notes = read(
        "pipeline_runs", {"task": "t", "started_at": "2026-12-16T02:00:00Z", "status": "SUCCEEDED"}
    )
    assert (clean["batch"], clean["pipeline"], clean["status"]) == ("2026-12-16T02:00:00Z", "t", "success")
    assert any("started_at stands in for it" in n for n in notes)


def test_every_declared_field_is_one_the_mapping_reads() -> None:
    read_fields = {f for s in MAPPING.sources for f in s["allow"]}
    declared = [f for fields in MAPPING.shapes.values() for f in fields]
    assert len(declared) == len(set(declared)) and set(declared) <= read_fields


@pytest.fixture
def case(tmp_path: Path) -> Path:
    source = sorted((ROOT / "eval/blind/bundles").iterdir())[0]
    shutil.copytree(source, tmp_path / "bundles" / "one")
    return tmp_path / "bundles"


def test_an_unknown_kind_of_dependency_still_gives_a_package(
    case: Path, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    path = case / "one" / "lineage.json"
    data = json.loads(path.read_text())
    for edge in data["edges"]:
        edge["kind"] = "reads_from"
    path.write_text(json.dumps(data))
    runner = Runner(Engines(migrator_engine, gateway_db, worker_db), settings_for(case, tmp_path / "runs"))
    assert asyncio.run(runner.run("one")).package["investigation"]


@pytest.mark.parametrize("stage", ["observe", "investigate", "diagnose"])
def test_a_stage_that_fails_leaves_a_package_that_says_so(
    stage: str,
    case: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    migrator_engine: Engine,
    gateway_db: Engine,
    worker_db: Engine,
) -> None:
    async def broken(*_: Any) -> Any:
        raise ValueError("a record nobody expected")

    monkeypatch.setattr(graph, stage, broken)
    runner = Runner(Engines(migrator_engine, gateway_db, worker_db), settings_for(case, tmp_path / "runs"))
    package = asyncio.run(runner.run("one")).package
    assert package["diagnosis"]["cause_grade"] == "Low"
    assert package["recommendation"]["status"] == "withheld_pending_evidence"
    assert f"the {stage} stage could not be completed" in json.dumps(package)


@pytest.mark.parametrize(
    ("name", "text", "suffix", "said"),
    [
        ("a.json", '{"a": 1}', ".json", None),
        ("a.txt", '[{"a": 1}]', ".json", "its content is JSON"),
        ("a.json", '{"a": 1}\n{"a": 2}', ".jsonl", "one JSON record per line"),
        ("a.jsonl", '{"a": 1}\n{"a": 2}\n{"a": ', ".jsonl", "1 of 3 lines"),
        ("a.json", "{'a': [1, 2,],}", ".json", "read leniently"),
        ("a.json", '{"a": ', ".json", None),
        ("a.log", "2026-12-18T02:00:00Z ERROR x", ".log", None),
    ],
)
def test_a_file_is_opened_as_what_it_contains(name: str, text: str, suffix: str, said: str | None) -> None:
    path, _, note = opened(Path(name), text)
    assert path.suffix == suffix
    assert note is None if said is None else said in str(note)


def test_the_encodings_that_windows_tools_write_are_read() -> None:
    for encoding in ("utf-8", "utf-8-sig", "utf-16"):
        assert decoded('{"é": 1}'.encode(encoding)) == '{"é": 1}'
