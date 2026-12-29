import json
import re
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.test_worker_e2e import run_case

NOTATION = re.compile(r"\w+\.\w+(?:\.\w+)? on |\. \(|_table\b|_job\b(?=\))|What would show it|; [A-Z]")


async def test_an_equal_meaning_is_stated_with_the_contracts_that_prove_it(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    change = package["recommendation"]["proposed_change"]
    assert "same verified meaning" in change["basis"]
    kinds = [
        r["source_type"] for r in package["evidence"]["records"] if r["evidence_id"] in change["evidence_ids"]
    ]
    assert kinds.count("data_contract") == 2 and "repo_file" in kinds


@pytest.mark.parametrize(
    ("name", "listed"),
    [("unfamiliar_mechanism", "no permitted read returns it"), ("a2_thin", " on the ")],
)
async def test_advice_without_a_cause_is_short_and_free_of_internal_notation(
    name: str, listed: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, name, migrator_engine, gateway_db, worker_db)
    advice = package["recommendation"]
    assert advice["status"] == "withheld_pending_evidence"
    assert "is not established" in advice["description"] and len(advice["description"]) < 330
    assert not NOTATION.search(advice["description"]), advice["description"]

    assert any(listed in m for m in advice["prerequisites"]), advice["prerequisites"]


@pytest.mark.parametrize(
    "name", ["unfamiliar_mechanism", "a2_thin", "sc_missing", "dp_missing", "gc_missing"]
)
async def test_an_observation_that_was_not_made_is_not_told_as_one(
    name: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, name, migrator_engine, gateway_db, worker_db)
    missing = package["diagnosis"]["missing_checks"]
    asked = [m for m in missing if "(needs " in m or "(undecided: " in m]
    assert all(m.startswith("Whether ") for m in asked), asked
    assert "_table)" not in json.dumps(missing) and ". (" not in json.dumps(missing)


async def test_properties_that_are_open_for_one_reason_are_named_together(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    reason = package["recommendation"]["withheld_reason"]
    assert "unit, scale, null policy and currency are not documented for the old field" in reason
    told = re.findall(r"not documented for (the old field(?: and the new field)?)", reason)
    assert sorted(told) == ["the old field", "the old field and the new field"]
    assert reason.count("not documented") == len(told)
