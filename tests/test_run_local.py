import json
import subprocess
import sys
from pathlib import Path

from eval.inprocess import ROOT


def start(folder: str, output: Path) -> subprocess.Popen[str]:
    command = [sys.executable, "-m", "eval.run_local", str(ROOT / folder), "--output", str(output)]
    return subprocess.Popen(command, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def test_two_runs_side_by_side_both_finish(tmp_path: Path) -> None:
    folders = {"golden": "eval/cases/golden", "k20-decoy-release": "eval/blind2/folders/k20_decoy_release"}
    running = {label: start(folder, tmp_path / label) for label, folder in folders.items()}
    for label, process in running.items():
        printed, errors = process.communicate(timeout=120)
        assert process.returncode == 0, errors[-2000:]
        assert "What should change:" in printed and "Confidence:" in printed
        files = tmp_path / label / label
        assert sorted(p.name for p in files.iterdir()) == [
            "package.json",
            "report.html",
            "trace.ndjson",
            "usage.json",
        ]
        assert (
            json.loads((files / "package.json").read_text())["review"]["decision_state"] == "awaiting_review"
        )
