import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import ROOT, Engines, Runner, settings_for

CLOCKS = {
    "created_at",
    "retrieval_time",
    "elapsed_s",
    "fingerprint",
    "started_at",
    "finished_at",
    "resources",
    "runtime_ms",
    "duration_ms",
}


def comparable(package: dict[str, Any]) -> Any:
    names = package["investigation"]["handles"]
    text = json.dumps(package, default=str)
    for handle, name in names.items():
        text = text.replace(handle, f"handle of {name}")
    text = re.sub(r"\b(?:INC-|run_|att_|rh_)\w+", "ID", text)

    def strip(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k not in CLOCKS}
        return [strip(v) for v in value] if isinstance(value, list) else value

    return strip(json.loads(text))


@pytest.mark.parametrize(
    ("suite", "label"),
    [("eval/cases", "golden"), ("eval/cases", "dq_missing"), ("eval/fresh/bundles", "sc_confirmed")],
)
def test_two_runs_give_the_same_package(
    suite: str, label: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    runner = Runner(Engines(migrator_engine, gateway_db, worker_db), settings_for(ROOT / suite, tmp_path))
    first, second = (comparable(asyncio.run(runner.run(label)).package) for _ in range(2))
    assert [first["identity"]["degraded_reasons"], second["identity"]["degraded_reasons"]] == [[], []]
    assert first["evidence"]["records"] and first == second
