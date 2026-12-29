import pytest

from eval.strict import strict_evidence
from tests.repair_kit import Lab
from tests.test_tracer_review import example


@pytest.mark.parametrize(
    ("label", "note", "declared", "allow"),
    [
        ("clean", "Both fields use USD cents and exclude freight.", True, True),
        ("standalone", "net_cents excludes freight and net_amount_minor includes freight.", True, False),
        (
            "preface",
            "Both fields use USD cents, but net_cents excludes freight and net_amount_minor includes freight.",
            True,
            False,
        ),
        (
            "ambiguous",
            "Both fields use USD cents, but net_cents excludes freight and net_amount_minor includes freight.",
            False,
            False,
        ),
        (
            "parcel",
            "Both amounts are in cents, but the former is per parcel and the latter per shipment.",
            True,
            False,
        ),
        ("reverse", "Both fields use USD cents, with a polarity reversal for returned items.", True, False),
    ],
)
def test_rename_with_compound_note(lab: Lab, label: str, note: str, declared: bool, allow: bool) -> None:
    files = example(label)
    active = files["contracts.json"]["contracts"][-1]
    if not declared:
        active["fields"][0].pop("equivalent_to", None)
    active["migration_note"] = note
    seen = lab.investigate(files, label)
    assert seen.verdict == "REAL"
    assert any(r["values"].get("migration_note") == note for r in seen.records("data_contract"))
    assert seen.diagnosis["leading_mechanism"] == "field_changed_at_source_reader_unchanged"
    advice = seen.advice
    if allow:
        assert advice["status"] == "proposed_not_applied"
        assert advice["proposed_change"]["kind"] == "code_patch"
    else:
        assert advice["proposed_change"] is None, (advice["advice_grade"], advice["before_after"])
        assert advice["status"] == "withheld_pending_evidence"
        assert advice["advice_grade"] != "High"


def test_conflicting_nested_business_rules(lab: Lab) -> None:
    files = example("nested")
    old, new = files["contracts.json"]["contracts"]
    old["fields"][0]["business_rules"] = {"includes_freight": False, "grain": "shipment"}
    new["fields"][0]["business_rules"] = {"includes_freight": True, "grain": "parcel"}
    seen = lab.investigate(files, "nested")
    assert seen.verdict == "REAL"
    assert seen.advice["proposed_change"] is None


@pytest.mark.parametrize("label", ["positive", "badrow", "unknownsample"])
def test_sample_completeness(lab: Lab, label: str) -> None:
    files = example(label)
    field = files["contracts.json"]["contracts"][-1]["fields"][0]
    rows = [{"key": "order-1", "old": 9200, "new": 9200}]
    if label == "badrow":
        rows.append("not available")
    elif label == "unknownsample":
        rows = [{"key": "order-1", "old": "unknown", "new": "unknown"}]
    field["reconciliation"] = rows
    seen = lab.investigate(files, label)
    issues = strict_evidence(seen.package)["edit_issues"]
    if label == "positive":
        assert seen.advice["proposed_change"] is not None
        assert not issues
    else:
        assert seen.advice["proposed_change"] is None, (seen.advice["advice_grade"], issues)
