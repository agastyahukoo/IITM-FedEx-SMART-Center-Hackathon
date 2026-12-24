import asyncio
import json
import shutil
from pathlib import Path

from sqlalchemy import Engine

from eval.export_check import FILES
from eval.inprocess import Engines
from eval.submission import SUITES, clear_work, declaration, export_suite, labels, ready, write_index


def test_every_practice_and_challenge_case_is_exported() -> None:
    assert len(labels(SUITES["practice"])) == 48
    assert len(labels(SUITES["challenge"])) == 49


def test_exported_folders_pass_the_export_check(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path: Path
) -> None:
    cases = tmp_path / "cases"
    for label in labels(SUITES["practice"])[:2]:
        shutil.copytree(SUITES["practice"] / label, cases / label)
    engines = Engines(migrator_engine, gateway_db, worker_db)
    usages, problems, rows = asyncio.run(export_suite("practice", cases, engines, tmp_path / "out", None))
    assert problems == []
    assert len(usages) == len(rows) == 2
    clear_work(tmp_path / "out")
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["practice"], "unmasked inputs were left behind"
    write_index(tmp_path / "out", rows, 2, False)
    index = (tmp_path / "out/index.html").read_text()
    for row in rows:
        link = f"practice/{row['incident']}/report.html"
        assert f'href="{link}"' in index and (tmp_path / "out" / link).is_file()
    for folder in (tmp_path / "out/practice").iterdir():
        assert sorted(p.name for p in folder.iterdir()) == sorted(FILES)
        package = json.loads((folder / "package.json").read_text())
        assert package["identity"]["status"] == "awaiting_review"
        assert package["review"]["decision_state"] == "awaiting_review"


def test_declaration_states_model_use_and_totals() -> None:
    usages = [
        {"model_name": "disabled", "model_calls": 0, "source_calls": {"logs.query": 2, "alert.get": 1}},
        {"model_name": "disabled", "model_calls": 0, "source_calls": {"alert.get": 1}},
    ]
    text = declaration(
        {"practice": 2}, usages, False, {"mode": "rules_only", "verification": "not requested"}
    )
    assert "Local model: off" in text
    assert "Model mode requested: rules_only; verification: not requested" in text
    assert "Token counts: none (2)" in text
    assert "| tool calls | 4 |" in text and "| alert.get | 2 |" in text
    assert "External services contacted: none" in text


def test_raw_folders_are_imported_and_a_selection_is_kept_to(tmp_path: Path) -> None:
    root, chosen = ready("raw_folders", SUITES["raw_folders"], tmp_path, ["k20_decoy_release"])
    assert chosen == ["k20_decoy_release"] and (root / chosen[0] / "manifest.json").is_file()
    assert ready("practice", SUITES["practice"], tmp_path, ["golden"])[1] == ["golden"]
