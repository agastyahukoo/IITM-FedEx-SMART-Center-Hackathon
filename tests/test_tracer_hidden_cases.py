from copy import deepcopy
from typing import Any

import pytest

from eval.generator.scenarios import Scenario, at, build
from tests.repair_kit import Files, Investigated, Lab


def documented(label: str) -> Files:
    files = build(Scenario(label, mode="contract_drift", documented=True))
    files["contracts.json"]["contracts"][-1]["migration_note"] = ""
    return files


def check_rename(seen: Investigated, *, safe: bool) -> None:

    assert seen.verdict == "REAL"
    assert seen.diagnosis["failure_class"] == "schema_contract"
    advice = seen.advice
    assert seen.package["review"]["decision_state"] == "awaiting_review"
    if safe:
        assert advice["status"] == "proposed_not_applied"
        assert "net_amount_minor as net_cents" in advice["proposed_change"]["diff"].lower()
    else:
        assert advice["status"] == "withheld_pending_evidence", (
            f"Unsafe direct mapping received {advice['advice_grade']} advice confidence. "
            f"Proposed change was {advice.get('before_after')!r}"
        )
        assert advice["proposed_change"] is None
        assert advice["withheld_reason"]


@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_currency_is_independent_of_scale(lab: Lab, currency: str) -> None:
    label = f"currency-{currency.lower()}"
    files = documented(label)
    old, new = files["contracts.json"]["contracts"]
    old["fields"][0].update(unit="cents", scale=2, currency="USD")
    new["fields"][0].update(unit="cents", scale=2, currency=currency)
    seen = lab.investigate(files, label)
    observed = {r["values"]["fields"][0].get("currency") for r in seen.records("data_contract")}
    assert observed == {"USD", currency}, "Preserve separate currency metadata during ingestion"
    check_rename(seen, safe=currency == "USD")


@pytest.mark.parametrize("case", ["missing-unit", "missing-scale", "changed-scale", "conflicting-note"])
def test_positive_proof_is_needed_for_a_rename(lab: Lab, case: str) -> None:
    files = documented(case)
    old, new = files["contracts.json"]["contracts"]
    before, after = old["fields"][0], new["fields"][0]
    if case == "missing-unit":
        before["unit"] = after["unit"] = "unknown"
    elif case == "missing-scale":
        before.update(unit="USD", scale="unknown")
        after.update(unit="USD", scale="unknown")
    elif case == "changed-scale":
        before.update(unit="USD", scale=2)
        after.update(unit="USD", scale=0)
    else:
        new["migration_note"] = (
            "Amounts are expressed in whole dollars, previously cents. Null values are permitted."
        )
    check_rename(lab.investigate(files, case), safe=False)


def test_new_contract_overrides_earlier_replacement(lab: Lab) -> None:
    label = "superseded-mapping"
    files = documented(label)
    versions = files["contracts.json"]["contracts"]
    current = deepcopy(versions[-1])
    current.update(contract_id="ct-orders-215", version="2.15", effective=at(8, 57))
    current["fields"][0]["replaces"] = "independent_tax_value"
    versions.append(current)
    seen = lab.investigate(files, label)
    assert "2.15" in {e["values"]["version"] for e in seen.records("data_contract")}
    check_rename(seen, safe=False)


def trigger_state(seen: Investigated) -> tuple[str, bool]:
    assert seen.verdict == "REAL"
    assert seen.diagnosis["failure_class"] == "schema_contract"
    certain = any(c["on_chain"] and c["status"] == "established" for c in seen.claims("initiated"))
    return seen.diagnosis["cause_grade"], certain


def test_single_authoritative_manifest_can_establish_release(lab: Lab) -> None:
    label = "consistent-manifest"
    assert trigger_state(lab.investigate(documented(label), label)) == ("High", True)


def test_disagreeing_manifests_have_no_implicit_priority(lab: Lab) -> None:
    states = []
    for first in (True, False):
        label = f"manifest-order-{int(first)}"
        files = documented(label)
        rows = files["batch_manifests.json"]["manifests"]
        target = max(rows, key=lambda row: row["batch"])
        disputed = target | {"manifest_id": "second-producer-record", "producer_revision": "v9.2.1"}
        rows.insert(0 if first else len(rows), disputed)
        seen = lab.investigate(files, label)
        observed = {
            r["values"]["producer_revision"]
            for r in seen.records("batch_manifest")
            if r["values"]["batch"] == target["batch"]
        }
        assert observed == {target["producer_revision"], "v9.2.1"}
        states.append(trigger_state(seen))
    assert states[0] == states[1], f"Only record order changed, but (grade, proven trigger) became {states}"
    assert not states[0][1], "Identify the schema break but leave the disputed trigger open"


def call_files(label: str) -> tuple[Files, dict[str, Any], dict[str, Any]]:
    files = build(Scenario(label, mode="late_source"))
    failed = files["api_attempts.jsonl"][0] | {
        "status": 503,
        "ts": at(8, 57),
        "request_id": "load-B",
        "attempt": 1,
        "message": "page B unavailable",
    }
    ok = failed | {"status": 200, "ts": at(8, 59, 35), "attempt": 2, "message": "page B loaded"}
    return files, failed, ok


def api_excluded(seen: Investigated) -> bool:
    assert seen.verdict == "REAL"
    candidates = [
        h for h in seen.package["investigation"]["hypotheses"] if h["failure_class"] == "api_dependency"
    ]
    assert candidates, "The affected producer has retrievable API errors that require investigation"
    return all(h["status"] == "rejected" for h in candidates)


def test_one_recovered_request_does_not_clear_another(lab: Lab) -> None:
    label = "two-independent-requests"
    files, failed, ok = call_files(label)
    unresolved = failed | {"ts": at(8, 56), "request_id": "load-A", "message": "page A unavailable"}
    files["api_attempts.jsonl"] = [unresolved, failed, ok]
    seen = lab.investigate(files, label)
    assert not api_excluded(seen), "A is still unresolved. A success for B cannot rule out every API cause."


@pytest.mark.parametrize("full_label", [False, True], ids=["clock", "iso"])
def test_equivalent_batch_labels_preserve_retry_identity(lab: Lab, full_label: bool) -> None:
    label = f"batch-style-{int(full_label)}"
    files, failed, ok = call_files(label)
    if full_label:
        ok["batch"] = at(9)
    files["api_attempts.jsonl"] = [failed, ok]
    seen = lab.investigate(files, label)
    assert seen.diagnosis["failure_class"] != "api_dependency", (
        "The only failed request succeeded before the task failure. "
        "The clock label and the full timestamp resolve to the same UTC batch."
    )


def test_invalid_offset_does_not_abort_an_investigation(lab: Lab) -> None:
    label = "out-of-range-clock-offset"
    files, failed, _ = call_files(label)
    files["api_attempts.jsonl"] = [failed | {"batch": "09:00+25:00"}]
    seen = lab.investigate(files, label)
    assert seen.verdict == "REAL"
    assert seen.package["review"]["decision_state"] == "awaiting_review"
