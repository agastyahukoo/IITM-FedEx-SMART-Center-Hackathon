import asyncio
import json
import shutil
from pathlib import Path

from sqlalchemy import Engine

from eval.inprocess import Engines
from eval.submission import SUITES, export_suite
from eval.validate import validate


def failing(report: dict, category: str) -> list[str]:
    return [p for f in report["categories"][category]["failures"] for p in f["problems"]]


def test_validation_passes_clean_exports_and_names_each_tampering(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path: Path
) -> None:
    cases = tmp_path / "cases"
    shutil.copytree(SUITES["practice"] / "golden", cases / "golden")
    out = tmp_path / "out"
    asyncio.run(export_suite("practice", cases, Engines(migrator_engine, gateway_db, worker_db), out, None))
    clean = validate([out])
    assert clean["folders"] == 1
    assert all(not v["failures"] for v in clean["categories"].values())
    folder = out / "practice/golden"
    package = json.loads((folder / "package.json").read_text())
    package["recommendation"]["status"] = "applied"
    package["diagnosis"]["claims"][0]["origin"] = "model"
    package["diagnosis"]["claims"][1]["supporting_ids"] = []
    package["diagnosis"]["root_cause_statement"] += " Contact ops.lead@example.com."
    (folder / "package.json").write_text(json.dumps(package))
    report = validate([out])
    assert any("applied" in p for p in failing(report, "decision state"))
    assert any("model claim" in p for p in failing(report, "model contribution declared"))
    assert failing(report, "claims supported by citations")
    assert any("email" in p for p in failing(report, "privacy"))
    assert any("root cause differs" in p for p in failing(report, "JSON and HTML agree"))
