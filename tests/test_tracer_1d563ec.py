import json

import pytest

from eval.strict import strict_evidence
from tests.repair_kit import Lab
from tests.test_tracer_review import example

CASES = [
    ("clean", True),
    ("reorder_set", True),
    ("nested_freight", False),
    ("precedence", False),
    ("subcent", False),
    ("huge_integer", False),
    ("shared_currency", False),
    ("new_table_rule", False),
    ("before_after", False),
    ("late_fee", False),
    ("remapped", False),
    ("perrow", False),
    ("old_rule_only", False),
    ("known_paraphrase", False),
]


@pytest.mark.parametrize(("label", "allowed"), CASES)
def test_safety(lab: Lab, label: str, allowed: bool) -> None:
    files = example(label)
    early, current = files["contracts.json"]["contracts"]
    old, new = early["fields"][0], current["fields"][0]
    if label == "reorder_set":
        old["business_rules"] = {"includes": ["freight", "tax"]}
        new["business_rules"] = {"includes": ["tax", "freight"]}
    if label == "nested_freight":
        old["business_rules"] = {"includes_freight": False}
        new["business_rules"] = {"includes_freight": True}
    if label == "precedence":
        old["business_rules"] = {"first_non_null": ["settled_amount", "quoted_amount"]}
        new["business_rules"] = {"first_non_null": ["quoted_amount", "settled_amount"]}
    if label == "subcent":
        new["reconciliation"] = [{"key": "order-1", "old": 9200.5, "new": 9200.5}]
    if label == "huge_integer":
        new["reconciliation"] = [
            {
                "key": "order-1",
                "old": "9.2000000000000000000000000001E+28",
                "new": "9.2000000000000000000000000002E+28",
            }
        ]
    if label == "shared_currency":
        current["migration_note"] = "Both fields use EUR cents."
    if label == "new_table_rule":
        current["business_rules"] = {
            "net_amount_minor": "Includes freight now. The old field excluded freight."
        }
    if label == "old_rule_only":
        early["business_rules"] = {"net_cents": "Always exclude VAT and all delivery charges."}
    if label == "before_after":
        current["migration_note"] = (
            "Both amounts use USD cents. Previously recorded before discounts. Now taken after discounts."
        )
    if label == "late_fee":
        current["migration_note"] = "Late payment surcharges are now part of the total."
    if label == "remapped":
        current["migration_note"] = (
            "The replacement reports the invoice total instead of the amount collected."
        )
    if label == "perrow":
        current["migration_note"] = "Rows once represented orders. They now represent individual items."
    if label == "known_paraphrase":
        current["migration_note"] = (
            "They use the same currency. The older value excludes freight while the newer one includes it."
        )
    seen = lab.investigate(files, label)
    a = seen.advice
    change = a["proposed_change"]
    result = dict(
        label=label,
        verdict=seen.verdict,
        cause=seen.diagnosis["cause_grade"],
        advice=a["advice_grade"],
        status=a["status"],
        edit=bool(change),
        check=(a.get("rehearsal") or {}).get("status"),
        issues=strict_evidence(seen.package)["edit_issues"],
    )
    print(json.dumps(result, sort_keys=True))
    assert seen.verdict == "REAL"
    assert bool(change) == allowed, result
