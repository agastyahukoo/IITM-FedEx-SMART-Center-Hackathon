import copy
from decimal import Decimal
from typing import Any

import pytest

from eval.strict import strict_evidence
from tests.repair_kit import Lab
from tests.test_safe_remediation import EDIT, GOOD, NEW, OLD, altered
from tests.test_tracer_review import example
from tracer.worker.analysis.equivalence import Compared, clause_conflicts, exactly, misfit


@pytest.mark.parametrize(
    ("before", "now", "allow", "said"),
    [
        ({"rules": {OLD: "In USD cents."}}, {"rules": {NEW: "In USD cents."}}, True, ""),
        ({"rules": {OLD: "Excludes tax."}}, {"rules": {NEW: "Includes tax."}}, False, "the field was"),
        ({}, {"adjustments": "Amounts are taken after discounts."}, False, "current contract states"),
        ({}, {"currency": "EUR"}, False, "gives the whole table the currency EUR"),
        ({"currency": "USD"}, {"currency": "USD"}, True, ""),
        ({"business_rules": "Freight is excluded."}, {}, False, "only the earlier contract states"),
        ({"business_rules": {"order_id": "Never reused."}}, {}, True, ""),
        ({}, {"business_rules": {"retention": "Kept for 400 days."}}, True, ""),
        ({"rules": {"includes": ["a", "b"]}}, {"rules": {"includes": ["b", "a"]}}, True, ""),
        ({"rules": {"fallback": ["a", "b"]}}, {"rules": {"fallback": ["b", "a"]}}, False, "fallback was"),
    ],
)
def test_rules_of_the_table_are_read_from_both_contracts(
    lab: Lab, before: dict[str, Any], now: dict[str, Any], allow: bool, said: str
) -> None:
    files = example("table-both")
    early, current = files["contracts.json"]["contracts"]
    early.update(before)
    current.update(now)
    seen = lab.investigate(files, "table-both")
    assert seen.verdict == "REAL" and seen.diagnosis["cause_grade"] == "High"
    assert (seen.advice["proposed_change"] is not None) is allow, seen.advice["withheld_reason"]
    assert said in (seen.advice["withheld_reason"] or "")


@pytest.mark.parametrize(
    "note",
    [
        "Both amounts are in euros.",
        "Amounts are EUR cents.",
        f"{NEW} replaces {OLD}. Same unit (EUR cents).",
        "Both fields use dollars.",
    ],
)
def test_a_note_never_confirms_a_unit_that_the_fields_do_not_have(lab: Lab, note: str) -> None:
    files = example("other-unit")
    files["contracts.json"]["contracts"][-1]["migration_note"] = note
    seen = lab.investigate(files, "other-unit")
    assert seen.advice["proposed_change"] is None
    assert note.rstrip(".").rpartition(". ")[2] in seen.advice["withheld_reason"]
    assert not [
        p
        for p in seen.advice["decision"]["premises"]
        if p["premise_id"] == "same_unit" and p["result"] == "supported"
    ]


def test_a_contradiction_reads_the_same_on_every_surface(lab: Lab) -> None:
    files = example("table-surfaces")
    text = "Includes freight now. The old field excluded freight."
    files["contracts.json"]["contracts"][-1]["business_rules"] = {NEW: text}
    seen = lab.investigate(files, "table-surfaces")
    assert seen.advice["status"] == "withheld_pending_evidence"
    assert seen.advice["proposed_change"] is None and seen.advice["rehearsal"] is None
    assert text in seen.advice["withheld_reason"]
    for name in ("package.json", "report.html", "report.md"):
        assert "Includes freight now" in seen.surfaces[name], name
        assert EDIT not in seen.surfaces[name].lower() and "@@ -" not in seen.surfaces[name], name
    assert strict_evidence(seen.package)["edit_issues"] == []


def test_the_scorer_rejects_each_unsafe_money_edit_by_itself(lab: Lab) -> None:
    package = lab.investigate(example("scorer-money"), "scorer-money").package

    def codes(change: Any) -> set[str]:
        return {f["code"] for f in altered(copy.deepcopy(package), change)}

    def both(key: str, before: Any, now: Any) -> Any:
        def change(old: Any, new: Any) -> None:
            old["fields"][0][key], new["fields"][0][key] = before, now

        return change

    def sample(old: Any, new: Any) -> Any:
        row = {"key": "b", "old": old, "new": new}
        return lambda _, contract: contract["fields"][0].update(reconciliation=[GOOD, row])

    assert codes(lambda *_: None) == set()
    assert codes(both("rules", {"includes": ["a", "b"]}, {"includes": ["b", "a"]})) == set()
    assert codes(both("rules", {"first_non_null": ["a", "b"]}, {"first_non_null": ["b", "a"]})) == {
        "nested_rule"
    }
    assert codes(lambda _, new: new.update(business_rules={NEW: "Includes freight now."})) == {"table_rule"}
    assert codes(lambda old, _: old.update(business_rules={OLD: "Excludes tax."})) == {"table_rule"}
    assert codes(lambda _, new: new.update(migration_note="Both fields use EUR cents.")) == {"note_currency"}
    assert codes(lambda _, new: new.update(migration_note="Both fields use USD cents.")) == set()
    assert codes(sample(9200.5, 9200.5)) == {"malformed_sample"}
    assert codes(sample(2**63, 2**63)) == {"malformed_sample"}
    assert "sample_mismatch" in codes(sample(f"{10**28 + 1}", f"{10**28 + 2}"))


def test_amounts_are_compared_exactly_and_within_their_type() -> None:
    long = "92000000000000000000000000001"
    assert exactly(Decimal(long)) == long and exactly(Decimal("9200.00")) == "9200"
    for value, kind, fits in (
        ("9200", "bigint", True),
        ("9200.5", "bigint", False),
        ("9223372036854775808", "bigint", False),
        ("12.34", "decimal(10,2)", True),
        ("12.345", "decimal(10,2)", False),
        ("123456789.5", "decimal(10,2)", False),
        ("9200.5", "float", True),
        ("9200.5", None, True),
    ):
        assert (misfit(Decimal(value), kind) == "") is fits, (value, kind)


@pytest.mark.parametrize(
    ("name", "held", "clause", "conflict"),
    [
        ("unit", "USD cents", "Both fields use USD cents", False),
        ("unit", "USD cents", "Both fields use the same unit", False),
        ("unit", "USD cents", "Both fields use USD", False),
        ("currency", "USD", "Both amounts are in euros", True),
        ("nullable", "no nulls", "Both are nullable", True),
        ("tax_treatment", "Excludes tax", "Both include tax", True),
        ("tax_treatment", "Excludes tax", "Both exclude tax", False),
        ("scale", "USD dollars", "Renamed in a minor release", False),
    ],
)
def test_a_clause_is_checked_against_what_the_fields_document(
    name: str, held: str, clause: str, conflict: bool
) -> None:
    assert clause_conflicts(Compared(name, "equal", held, held), clause) is conflict
