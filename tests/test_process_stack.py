import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers import write_bundle

ROOT = Path(__file__).resolve().parent.parent
ALERT = {
    "environment": "production",
    "project": "zephyr-prod",
    "source": "monitoring",
    "rule": "task_failed",
    "fired_at": "2026-12-14T09:03:00Z",
    "resource": {"name": "zephyr_stage_orders", "type": "task"},
    "message": "task zephyr_stage_orders failed for batch 09:00",
    "source_event_id": "stack-test",
}


@pytest.mark.parametrize(
    ("milestone", "case", "advice"),
    [
        (1, "golden_documented", "none"),
        (2, "golden_documented", "proposed_not_applied"),
        (2, "golden", "withheld_pending_evidence"),
    ],
)
def test_real_services_start_and_publish_a_package_for_a_signed_alert(
    tmp_path: Path, milestone: int, case: str, advice: str
) -> None:
    sources = tmp_path / "sources"
    shutil.copytree(write_bundle(tmp_path / "recorded", case), sources / "zephyr-prod")
    (sources / "zephyr-prod" / "manifest.json").unlink()
    alert = tmp_path / "alert.json"
    alert.write_text(json.dumps(ALERT))
    output = tmp_path / "out"
    done = subprocess.run(
        [sys.executable, "-m", "eval.stack", str(alert), "--milestone", str(milestone)]
        + ["--sources", str(sources), "--output", str(output), "--database", "tracer_stack_test_tmp"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    [result] = json.loads((output / "stack.json").read_text())["results"]
    assert result["milestone"] == milestone and result["status"] == "awaiting_review"
    assert result["verdict"] == "REAL" and result["first_failing_component"] == "zephyr_stage_orders"
    assert result["input"] == "live_collection" and result["files"] > 5 and not result["export_problems"]
    assert result["review"] == "awaiting_review"
    assert result["recommendation"] == advice
    logs = "".join(p.read_text() for p in (output / "logs").glob("*.log"))
    assert "Traceback" not in logs
