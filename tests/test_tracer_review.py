import pytest

from eval.generator.scenarios import Scenario, build
from tests.repair_kit import Files, Lab


def example(label: str) -> Files:
    return build(Scenario(label, mode="contract_drift", documented=True))


def test_positive_control(lab: Lab) -> None:
    seen = lab.investigate(example("baseline"), "baseline")
    assert seen.verdict == "REAL"
    assert seen.advice["status"] == "proposed_not_applied"
    assert seen.advice["proposed_change"]["kind"] == "code_patch"


@pytest.mark.parametrize("label", ["changedunit", "type", "missing", "onlyafter"])
def test_negative_controls(lab: Lab, label: str) -> None:
    files = example(label)
    new = files["contracts.json"]["contracts"][-1]
    if label == "changedunit":
        new["fields"][0]["unit"] = "USD dollars"
    elif label == "type":
        files["schema_snapshots.json"]["snapshots"][-1]["columns"][2]["type"] = "STRING"
    elif label == "missing":
        files.pop("contracts.json")
    else:
        new["effective"] = "2026-12-14T09:22:00Z"
    seen = lab.investigate(files, label)
    assert seen.advice["proposed_change"] is None


@pytest.mark.parametrize(
    ("label", "note"),
    [
        (
            "meaning",
            "net_amount_minor replaces net_cents. The new field includes VAT. The old field excluded VAT.",
        ),
        (
            "meaning2",
            "net_amount_minor is the full order total before refunds. net_cents was the order total after refunds.",
        ),
    ],
)
def test_same_units_do_not_prove_same_business_definition(lab: Lab, label: str, note: str) -> None:
    files = example(label)
    files["contracts.json"]["contracts"][-1]["migration_note"] = note
    seen = lab.investigate(files, label)
    assert any(note == r["values"].get("migration_note") for r in seen.records("data_contract"))
    proposed = seen.advice.get("proposed_change") or {}
    assert "net_amount_minor as net_cents" not in proposed.get("diff", "").lower(), (
        "The source definition changed. Withhold the direct alias until an owner confirms a mapping.",
        proposed.get("basis"),
    )


@pytest.mark.parametrize("label", ["otherjob", "laterjob"])
def test_job_link_requires_compatible_evidence(lab: Lab, label: str) -> None:
    files = example(label)
    job = files["warehouse_jobs.json"]["jobs"][0]
    if label == "otherjob":
        job["task"] = "independent_ledger_rebuild"
        job["referenced_tables"] = ["ledger_archive"]
    else:
        job["created_at"] = "2026-12-14T09:18:00Z"
        job["ended_at"] = "2026-12-14T09:19:00Z"
    seen = lab.investigate(files, label)
    assert seen.diagnosis["cause_grade"] != "High" and seen.advice["proposed_change"] is None, (
        "Reconcile conflicting job metadata before recommending an edit.",
        seen.diagnosis["cause_grade"],
        seen.advice["status"],
    )


def test_production_failure_cannot_be_established_by_staging_run(lab: Lab) -> None:
    files = example("environment")
    for run in files["pipeline_runs.json"]["runs"]:
        if run["batch"].endswith("09:00:00Z"):
            run["environment"] = "staging"
    seen = lab.investigate(files, "environment")
    assert seen.package["identity"]["environment"] == "production"
    staging = {
        r["evidence_id"] for r in seen.records("task_run") if r["values"].get("environment") == "staging"
    }
    wrong = [
        c["claim_id"]
        for c in seen.claims("failed")
        if c["on_chain"] and c["status"] == "established" and staging.intersection(c["supporting_ids"])
    ]
    assert not wrong, f"Staging records on the production failure chain: {wrong}"


def test_unexplained_failure_abstains(lab: Lab) -> None:
    files = example("assertion")
    for run in files["pipeline_runs.json"]["runs"]:
        if run["status"] == "failed":
            run["error"] = "Quality assertion failed: decimal rounding error exceeds 0.01"
            run["warehouse_job_id"] = None
    files.pop("warehouse_jobs.json")
    seen = lab.investigate(files, "assertion")
    assert seen.diagnosis["cause_grade"] != "High"
    assert seen.advice["proposed_change"] is None
