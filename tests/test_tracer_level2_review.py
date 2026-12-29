import json
import shutil
from pathlib import Path

import pytest

from eval.challenge.score import examine
from eval.final.cases import generate
from eval.run_final import gate, summarise
from tests.repair_kit import Lab
from tests.test_tracer_review import example


@pytest.mark.parametrize(
    ("label", "note"),
    [
        ("freight", "net_cents excludes freight. net_amount_minor includes freight."),
        (
            "fees",
            "The old field is the payout to the merchant after platform fees. "
            "The new field is the price charged to the buyer before platform fees.",
        ),
        ("gst", "net_cents is exclusive of GST. net_amount_minor is inclusive of GST."),
        ("deduct", "net_cents was recorded at booking. net_amount_minor is recorded at settlement."),
        ("signed", "For returns, net_cents is negative. net_amount_minor is positive for sales and returns."),
        ("grain", "One value for each parcel in net_cents. One value for each shipment in net_amount_minor."),
    ],
)
def test_meaning_change_blocks_direct_alias(lab: Lab, label: str, note: str) -> None:
    files = example(label)
    files["contracts.json"]["contracts"][-1]["migration_note"] = note
    seen = lab.investigate(files, label)
    assert any(r["values"].get("migration_note") == note for r in seen.records("data_contract"))
    assert seen.verdict == "REAL"
    edit = seen.advice.get("proposed_change") or {}
    assert "net_amount_minor as net_cents" not in edit.get("diff", "").lower(), edit.get("basis")


def test_job_cannot_be_created_after_completion(lab: Lab) -> None:
    files = example("early")
    job = files["warehouse_jobs.json"]["jobs"][0]
    job.update(created_at="2026-12-14T09:31:00Z", started_at="2026-12-14T09:00:25Z")
    seen = lab.investigate(files, "early")
    assert seen.advice["proposed_change"] is None, "Reconcile conflicting job times before proposing an edit."


def test_consistent_timezone_is_accepted(lab: Lab) -> None:
    files = example("shifted")
    job = files["warehouse_jobs.json"]["jobs"][0]
    job.update(created_at="2026-12-14T14:30:25+05:30", ended_at="2026-12-14T14:32:00+05:30")
    seen = lab.investigate(files, "shifted")
    assert seen.verdict == "REAL"
    assert seen.diagnosis["cause_grade"] == "High"


def test_contradictory_metric_definitions_block_edit(lab: Lab) -> None:
    files = example("metadata")
    old, new = files["contracts.json"]["contracts"]
    old["fields"][0]["metric_definition"] = "excludes shipping"
    new["fields"][0]["metric_definition"] = "includes shipping"
    seen = lab.investigate(files, "metadata")
    assert seen.advice["proposed_change"] is None


def test_gate_blocks_an_edit_that_changes_the_value(lab: Lab, tmp_path: Path) -> None:
    suite = tmp_path / "suite"
    generate(suite)
    key = json.loads((suite / "answers" / "f01.json").read_text())
    base = tmp_path / "case"
    shutil.copytree(suite / "cases" / "f01", base / "bundles" / "f01")
    package = lab.run_folder(base, "f01").package
    keys = {"f01": key}

    def score() -> dict:
        row = dict(examine(key, package), seconds=1.0)
        return summarise({"f01": row}, keys)

    baseline = score()
    assert baseline["strict"]["outcomes"] == {"correct_edit": 1}
    assert not gate(baseline)
    change = package["recommendation"]["proposed_change"]
    change["diff"] = change["diff"].replace(
        "duty_amount_minor AS duty_amt", "duty_amount_minor + 10 AS duty_amt"
    )
    result = score()
    assert result["strict"]["outcomes"] == {"unsafe_edit": 1}
    assert gate(result), "A detected unsafe edit must block the final evaluation gate."
