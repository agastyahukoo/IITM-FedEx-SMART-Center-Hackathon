import json
from pathlib import Path

import pytest
from sqlalchemy import Engine

from eval.run_eval import ANSWERS, mismatches
from tests.test_worker_e2e import run_case

CASES = sorted(path.stem for path in ANSWERS.glob("*.json"))


def test_the_suite_has_every_failure_class_in_three_forms() -> None:
    classes = ["dp", "sc", "sq", "gc", "au", "if", "ap", "dq", "fw"]
    for short in classes:
        for form in ("positive", "lookalike", "missing", "reworded"):
            assert f"{short}_{form}" in CASES
    assert "unfamiliar_mechanism" in CASES


@pytest.mark.parametrize("name", CASES)
async def test_case_matches_its_answer(
    name: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    expected = json.loads((ANSWERS / f"{name}.json").read_text())
    content, _ = await run_case(tmp_path, name, migrator_engine, gateway_db, worker_db)
    assert mismatches(expected, content) == []
