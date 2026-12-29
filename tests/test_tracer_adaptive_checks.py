from eval.generator.scenarios import at
from tests.fakes import ScriptedModelClient
from tests.repair_kit import Lab
from tests.test_tracer_review import example


def test_unknown_failure_keeps_comparison_and_rules_when_inference_is_unavailable(lab: Lab) -> None:
    files = example("adaptive-unknown")
    for run in files["pipeline_runs.json"]["runs"]:
        if run["status"] == "failed":
            run.update(
                error="Saffron ledger predicate returned an indeterminate result", warehouse_job_id=None
            )
            run["input_table"] = "ledger_snapshot"
            run["runtime"] = "ledger-runtime-v2"
        elif run["batch"] == at(8, 30):
            run["input_table"] = "ledger_snapshot"
            run["runtime"] = "ledger-runtime-v1"
    files.pop("warehouse_jobs.json")
    seen = lab.investigate(files, "adaptive-unknown", ScriptedModelClient(unavailable=True))
    assert seen.verdict == "REAL"
    assert seen.advice["proposed_change"] is None
    assert seen.diagnosis["cause_grade"] != "High"
    assert any(
        item["attribute"] == "runtime" and item["standing"] == "different"
        for item in seen.package["investigation"]["observed_differences"]
    )
    assert any(
        event["type"] == "check_selected" and event["payload"].get("next_step_reason")
        for event in seen.events
    )
