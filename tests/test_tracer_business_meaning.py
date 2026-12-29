from dataclasses import replace

import pytest

from eval.generator.scenarios import Names, Scenario, build
from tests.repair_kit import Lab
from tests.test_tracer_review import example


@pytest.mark.parametrize(
    ("note", "allowed"),
    [
        ("Tax is part of the current total. The prior amount was tax-exclusive.", False),
        ("The latest value is calculated prior to refund deductions.", False),
        ("The older total included VAT. The replacement does not include VAT.", False),
        ("Tax treatment did not change. Refund handling has not changed.", True),
        ("Finance reviewed the VAT terminology for the field catalogue.", True),
        ("Both fields exclude VAT.", True),
    ],
)
def test_notes_can_block_but_do_not_establish_continuity(lab: Lab, note: str, allowed: bool) -> None:
    files = example("meaning-note")
    files["contracts.json"]["contracts"][-1]["migration_note"] = note
    seen = lab.investigate(files, "meaning-note")
    assert seen.verdict == "REAL"
    assert seen.diagnosis["cause_grade"] == "High"
    assert (seen.advice["proposed_change"] is not None) == allowed
    if not allowed:
        assert seen.advice["status"] == "withheld_pending_evidence"
        assert seen.advice["advice_grade"] != "High"
        assert seen.advice.get("rehearsal") is None


@pytest.mark.parametrize(
    "variant", ["agrees", "definitions", "missing", "conflicts", "disagrees", "superseded"]
)
def test_active_contracts_determine_business_meaning(lab: Lab, variant: str) -> None:
    label = f"meaning-{variant}"
    names = replace(Names(), old_field="settled_pence", new_field="settlement_minor")
    files = build(Scenario(label, names=names, documented=True))
    contracts = files["contracts.json"]["contracts"]
    old, new = [c["fields"][0] for c in contracts]
    definition = {
        "metric_definition": "settled invoice amount",
        "tax_treatment": "exclusive",
        "adjustments": "credit notes deducted",
        "refund_treatment": "after refunds",
        "gross_net": "net",
        "grain": "invoice line",
        "time_basis": "settlement date utc",
        "aggregation": "none at source level",
        "currency_conversion": "source currency retained",
    }
    for values in (old, new):
        values.update(definition | {"unit": "GBP pence", "scale": 2, "currency": "GBP"})
    new["equivalent_to"] = new.pop("replaces")
    contracts[-1]["migration_note"] = ""
    if variant == "definitions":
        new.pop("equivalent_to")
    elif variant == "missing":
        new.pop("time_basis")
    elif variant == "conflicts":
        new["refund_treatment"] = "before refunds"
    elif variant == "disagrees":
        contracts.append(
            {
                **contracts[-1],
                "contract_id": "other-active",
                "fields": [{**new, "tax_treatment": "inclusive"}],
            }
        )
    elif variant == "superseded":
        contracts.insert(
            1,
            {
                **contracts[-1],
                "contract_id": "superseded",
                "effective": "2026-12-14T08:55:00Z",
                "fields": [{**new, "tax_treatment": "inclusive"}],
            },
        )
    seen = lab.investigate(files, label)
    assert seen.verdict == "REAL"
    assert any(r["values"]["fields"][0].get("grain") == "invoice line" for r in seen.records("data_contract"))
    decision = seen.advice["decision"]
    expected = variant in {"agrees", "definitions", "superseded"}
    assert decision["outcome"] == ("proposed" if expected else "withheld")
    if expected:
        assert "settlement_minor as settled_pence" in seen.advice["proposed_change"]["diff"].lower()
        assert seen.advice["rehearsal"]["status"] == "confirmed", seen.advice["rehearsal"]
        evidence = {r["evidence_id"] for r in seen.records("data_contract")}
        tax = next(p for p in decision["premises"] if p["premise_id"] == "same_tax_treatment")
        assert len(set(tax["evidence_ids"]) & evidence) == 2
    else:
        assert seen.advice["proposed_change"] is None
        assert seen.advice.get("rehearsal") is None
        dimension = {"missing": "time_basis", "conflicts": "refund_treatment", "disagrees": "tax_treatment"}
        assert any(
            p["premise_id"] == f"same_{dimension[variant]}" and p["result"] in {"unknown", "contradicted"}
            for p in decision["premises"]
        )
    if variant == "superseded":
        assert any(r["values"]["contract_id"] == "superseded" for r in seen.records("data_contract"))


def test_free_text_agreement_cannot_supply_a_missing_definition(lab: Lab) -> None:
    files = example("meaning-unsupported")
    old, new = files["contracts.json"]["contracts"]
    old["fields"][0]["grain"] = "order line"
    new["migration_note"] = "The business definition has not changed."
    seen = lab.investigate(files, "meaning-unsupported")
    assert seen.advice["proposed_change"] is None
    assert "grain" in seen.advice["withheld_reason"]
