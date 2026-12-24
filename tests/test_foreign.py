import json
from pathlib import Path

from eval.challenge.foreign import render
from eval.run_challenge import SUITES


def test_case_is_reexpressed_in_export_formats_and_imported(tmp_path: Path) -> None:
    case = SUITES["challenge"] / "cases" / "c40_offsets_runtime"
    bundle = render(case, tmp_path)
    exports = tmp_path / "raw" / case.name / "exports"
    assert sorted(p.name for p in exports.iterdir()) == [
        "jobs.json",
        "service_logs.json",
        "task_instances.jsonl",
    ]
    assert not (tmp_path / "raw" / case.name / "pipeline_runs.json").exists()
    manifest = json.loads((bundle / "manifest.json").read_text())
    alerts = json.loads((bundle / "alerts.json").read_text())["alerts"]
    assert manifest["environment"] == "production"
    assert manifest["data_cutoff"] >= "2026-10-07T07:30:00Z"
    assert alerts[0]["fired_at"] == "2026-10-06T23:30:00-08:00"
