import asyncio
from pathlib import Path

from sqlalchemy import text

from eval.inprocess import Runner, keep_earlier, settings_for
from tests.repair_kit import Lab, files_for, write_files


def test_a_runner_reads_its_own_folder_when_an_earlier_one_had_the_same_name(lab: Lab) -> None:
    first = lab.investigate(files_for("late_source", "same-name"), "same-name")
    base = lab.root / "second"
    write_files(base / "bundles", "same-name", files_for("late_source", "same-name"))
    runner = Runner(lab.engines, settings_for(base / "bundles", base / "runs"))
    with lab.engines.migrator.begin() as connection:
        connection.execute(text("update bundles set label = label where path not like :p"), {"p": f"{base}%"})
    second = asyncio.run(runner.run("same-name")).package
    assert second["observation"]["verdict"] == first.verdict == "REAL"
    assert second["evidence"]["records"]


def test_a_second_run_keeps_the_results_of_the_first(tmp_path: Path) -> None:
    output = tmp_path / "model_proof"
    keep_earlier(output)
    assert list(tmp_path.iterdir()) == []
    output.mkdir()
    (output / "report.md").write_text("first")
    keep_earlier(output)
    [kept] = tmp_path.iterdir()
    assert kept.name.startswith("model_proof-2") and (kept / "report.md").read_text() == "first"
