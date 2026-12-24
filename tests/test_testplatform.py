import asyncio
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from eval.run_live import investigate
from eval.semantic import semantic_issues
from testplatform.scenario import SCENARIOS, fresh


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(path.read_bytes())
    return h.hexdigest()


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_a_fresh_platform_scenario_is_collected_live_and_diagnosed(tmp_path: Path, scenario: str) -> None:
    sources = tmp_path / "sources"
    made = fresh(scenario, sources, seed=11, now=datetime.now(UTC))
    before = digest(sources)
    package = asyncio.run(
        investigate(sources, made.alert | {"source_event_id": f"t-{scenario}"}, tmp_path / "out")
    )
    assert digest(sources) == before
    assert package["identity"]["input_source"]["mode"] == "live_collection"
    assert package["observation"]["verdict"] == made.expected["verdict"]
    if made.expected.get("first_failing_component"):
        assert (
            package["observation"]["locations"]["first_failing_component"]
            == made.expected["first_failing_component"]
        )
    assert package["review"]["decision_state"] == "awaiting_review"
    assert semantic_issues(package) == []


def test_project_names_do_not_reveal_the_scenario(tmp_path: Path) -> None:
    names = {fresh(s, tmp_path, seed=3).project for s in SCENARIOS}
    assert len(names) == len(SCENARIOS)
    assert not any(
        word in name for name in names for s in SCENARIOS for word in s.split("_") if len(word) > 4
    )
