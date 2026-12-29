import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine

from eval.strict import strict_evidence
from tests.fakes import RoleScriptedClient, ScriptedModelClient
from tests.helpers import make_settings
from tests.repair_kit import Files, Investigated, Lab
from tests.test_api_core import login
from tests.test_review import body, published
from tests.test_tracer_review import example
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.domain.decision import validation_gap
from tracer.domain.reasoning import Rehearsal
from tracer.worker.analysis.eligibility import validation_of
from tracer.worker.analysis.equivalence import flattened, note_remark, statement_problem

OLD, NEW = "net_cents", "net_amount_minor"
CONFLICT = "Both fields use USD cents, but net_cents excludes freight and net_amount_minor includes freight."


def noted(label: str, note: str) -> Files:
    files = example(label)
    files["contracts.json"]["contracts"][-1]["migration_note"] = note
    return files


def pair(files: Files) -> tuple[dict[str, Any], dict[str, Any]]:
    old, new = files["contracts.json"]["contracts"]
    return old["fields"][0], new["fields"][0]


def premise(seen: Investigated, name: str) -> dict[str, Any]:
    return next(p for p in seen.advice["decision"]["premises"] if p["premise_id"] == name)


@pytest.mark.parametrize(
    "note",
    [
        CONFLICT,
        "net_amount_minor includes freight and net_cents excludes freight, though both use USD cents.",
        "While both are USD cents, one is taken before duties and the other after.",
        "Both columns are integers and freight is included in the second.",
        "Both fields use USD cents; the first is per parcel, the second per shipment.",
        "Both fields use USD cents (returns are negative).",
        "Both fields use USD cents - returns flipped.",
        "Both fields use USD cents except for returns.",
        "Both fields use USD cents and EUR cents.",
        "Both fields use USD cents and opposite signs.",
        "Both fields share the currency but not the tax scope.",
        "Both fields exclude freight in Europe.",
        "Both fields use USD cents and exclude freight before release 4.",
        "The unit has not changed, now per parcel.",
        "Same unit (USD cents), freight now included.",
        "Both use cents. The latter counts tax.",
        "Values are per parcel.",
        "Returned items carry a negative sign.",
    ],
)
def test_a_shared_fact_never_clears_an_exception(note: str) -> None:
    assert statement_problem(note, OLD, NEW)


@pytest.mark.parametrize(
    "note",
    [
        "Both fields use USD cents and exclude freight.",
        "Both fields exclude freight, and both use USD cents.",
        "Both fields exclude VAT and refunds.",
        "The two fields use the same currency and scale.",
        "Both fields are per shipment.",
        "Both amounts are stored in cents.",
        "Both hold the net payout amount.",
        "The amount and the meaning have not changed.",
    ],
)
def test_a_statement_about_both_fields_alone_is_not_a_conflict(note: str) -> None:
    assert statement_problem(note, OLD, NEW) is None
    assert note_remark(note, OLD, NEW) is None


def test_the_conflict_and_the_shared_fact_are_both_quoted_with_their_record(lab: Lab) -> None:
    seen = lab.investigate(noted("quoted", CONFLICT), "quoted")
    [note] = [r for r in seen.records("data_contract") if r["values"].get("migration_note") == CONFLICT]
    freight = premise(seen, "same_freight_treatment")
    assert freight["result"] == "contradicted" and freight["conflicting_ids"] == [note["evidence_id"]]
    assert CONFLICT in freight["finding"]
    unit = premise(seen, "same_unit")
    assert unit["result"] == "supported" and note["evidence_id"] in unit["evidence_ids"]
    assert "“Both fields use USD cents”" in unit["finding"]


@pytest.mark.parametrize(
    ("before", "now", "allow", "said"),
    [
        (
            {"includes": ["freight", "tax"], "grain": "Shipment"},
            {"grain": "shipment", "includes": ["tax", "freight"]},
            True,
            "",
        ),
        ({"rounding": {"digits": 2}}, {"rounding": {"digits": "2.0"}}, True, ""),
        ({"returns": {"sign": "negative"}}, {"returns": {"sign": "positive"}}, False, "returns, sign was"),
        (
            {"grain": "shipment"},
            {"grain": "shipment", "tax": "included"},
            False,
            "not documented for the other",
        ),
        ({"grain": "shipment"}, None, False, "documented for net_cents only"),
        ({"grain": "unknown"}, {"grain": "unknown"}, False, "not readable"),
    ],
)
def test_nested_rules_are_compared_leaf_by_leaf(
    lab: Lab, before: Any, now: Any, allow: bool, said: str
) -> None:
    files = example("nested-rules")
    old, new = pair(files)
    old["business_rules"] = before
    if now is not None:
        new["business_rules"] = now
    seen = lab.investigate(files, "nested-rules")
    assert seen.verdict == "REAL" and seen.diagnosis["cause_grade"] == "High"
    assert (seen.advice["proposed_change"] is not None) is allow, seen.advice["withheld_reason"]
    assert said in (seen.advice["withheld_reason"] or "")


def test_rules_that_are_too_deep_or_large_are_not_taken_as_equal(lab: Lab) -> None:
    deep: dict[str, Any] = {"grain": "shipment"}
    for _ in range(12):
        deep = {"inner": deep}
    with pytest.raises(ValueError):
        flattened(deep)
    with pytest.raises(ValueError):
        flattened({str(n): n for n in range(500)})
    files = example("deep-rules")
    for side in pair(files):
        side["business_rules"] = deep
    assert lab.investigate(files, "deep-rules").advice["proposed_change"] is None


def test_a_conflicting_rule_for_the_whole_table_withholds_the_edit(lab: Lab) -> None:
    files = example("table-rules")
    old, new = files["contracts.json"]["contracts"]
    old["business_rules"], new["business_rules"] = {"grain": "shipment"}, {"grain": "parcel"}
    seen = lab.investigate(files, "table-rules")
    assert seen.advice["proposed_change"] is None
    assert "for the whole table" in seen.advice["withheld_reason"]


GOOD = {"key": "order-1", "old": 9200, "new": 9200}


@pytest.mark.parametrize(
    ("rows", "allow", "said"),
    [
        (None, True, ""),
        ([GOOD, GOOD], True, ""),
        ([GOOD, {"key": 2, "old": "100", "new": 100.0}], True, ""),
        ([], False, "holds no rows"),
        ("order-1: 9200", False, "holds no rows"),
        ([GOOD, "not available"], False, "row 2 is not a record"),
        ([GOOD, None], False, "row 2 is not a record"),
        ([GOOD, {"key": "order-2", "old": 1}], False, "row 2: its new value is missing"),
        ([GOOD, {"key": "", "old": 1, "new": 1}], False, "row 2 has no usable key"),
        ([GOOD, {"key": ["a"], "old": 1, "new": 1}], False, "row 2 has no usable key"),
        ([GOOD, {"key": "a", "old": "pending", "new": "pending"}], False, "is not a number"),
        ([GOOD, {"key": "a", "old": "NaN", "new": "NaN"}], False, "placeholder"),
        ([GOOD, {"key": "a", "old": "Infinity", "new": "Infinity"}], False, "not a finite number"),
        ([GOOD, {"key": "a", "old": True, "new": True}], False, "is not a number"),
        ([GOOD, {**GOOD, "old": 1, "new": 1}], False, "repeats the key order-1"),
        ([GOOD] * 40 + [{"key": "last", "old": 1, "new": 2}], False, "1 of 2 keys"),
    ],
)
def test_every_supplied_row_has_to_be_usable(lab: Lab, rows: Any, allow: bool, said: str) -> None:
    files = example("rows")
    if rows is not None:
        pair(files)[1]["reconciliation"] = rows
    seen = lab.investigate(files, "rows")
    assert (seen.advice["proposed_change"] is not None) is allow, seen.advice["withheld_reason"]
    assert said in (seen.advice["withheld_reason"] or "")
    assert (
        any(p["premise_id"] == "values_reconcile" for p in seen.advice["decision"]["premises"]) is not allow
    )


def test_a_plain_text_column_keeps_its_proposal(lab: Lab) -> None:
    files = example("not-money")
    old, new = pair(files)
    for snapshot in files["schema_snapshots.json"]["snapshots"]:
        for column in snapshot["columns"]:
            if column["name"] in {OLD, NEW}:
                column["type"] = "STRING"
    for side in (old, new):
        side.update(type="STRING", unit="code", scale="1")
    new["reconciliation"] = [{"key": "order-1", "old": "HUB-7", "new": "HUB-7"}]
    seen = lab.investigate(files, "not-money")
    assert seen.advice["proposed_change"] is not None, seen.advice["withheld_reason"]
    new["reconciliation"].append({"key": "order-2", "old": "HUB-7", "new": "HUB-8"})
    assert lab.investigate(files, "not-money").advice["proposed_change"] is None


EDIT = f"{NEW} as {OLD}"


@pytest.mark.parametrize(
    "model",
    [
        None,
        ScriptedModelClient(unavailable=True),
        RoleScriptedClient(
            {
                "adviser": [
                    {
                        "description": f"Read {EDIT} in line 16.",
                        "risks": [],
                        "validation": [],
                        "rollback": "",
                        "proposed_grade": "High",
                    }
                ]
                * 3
            }
        ),
    ],
    ids=["disabled", "unavailable", "enabled"],
)
def test_a_conflict_is_withheld_on_every_surface_in_every_model_state(
    lab: Lab, model: ScriptedModelClient | None
) -> None:
    seen = lab.investigate(noted("surfaces", CONFLICT), "surfaces", model)
    advice = seen.advice
    assert seen.verdict == "REAL"
    assert seen.diagnosis["leading_mechanism"] == "field_changed_at_source_reader_unchanged"
    assert advice["status"] == "withheld_pending_evidence" and advice["advice_grade"] != "High"
    assert advice["proposed_change"] is None and advice["before_after"] is None
    assert advice["rehearsal"] is None and advice["validation_status"] is None
    assert any("mapping approved by the owner" in text.lower() for text in advice["prerequisites"])
    for name in ("package.json", "report.html", "report.md", "trace.ndjson"):
        assert EDIT not in seen.surfaces[name].lower() and "@@ -" not in seen.surfaces[name], name
    for name in ("report.md", "report.html"):
        assert "mapping approved by the owner" in seen.surfaces[name].lower()


def altered(package: dict[str, Any], change: Any) -> list[dict[str, Any]]:
    made = copy.deepcopy(package)
    contracts = [r for r in made["evidence"]["records"] if r["source_type"] == "data_contract"]
    old, new = (
        next(c["values"] for c in contracts if c["values"]["fields"][0]["name"] == name)
        for name in (OLD, NEW)
    )
    change(old, new)
    return list(strict_evidence(made)["edit_findings"])


def test_the_scorer_finds_each_inconsistency_without_the_runtime(lab: Lab) -> None:
    package = lab.investigate(example("scorer-direct"), "scorer-direct").package
    assert strict_evidence(package)["edit_findings"] == []

    def rows(*listed: Any) -> list[dict[str, Any]]:
        return altered(package, lambda _, new: new["fields"][0].update(reconciliation=list(listed)))

    assert rows(GOOD) == []
    for bad, row, reason in (
        ("not available", 2, "not a record"),
        ({"key": "a", "old": "unknown", "new": "unknown"}, 2, "placeholder"),
        ({"key": "a", "old": "pending", "new": "pending"}, 2, "not a number"),
        ({"key": "a", "old": "inf", "new": "inf"}, 2, "not finite"),
        ({"old": 1, "new": 1}, 2, "no key"),
        ({**GOOD, "old": 7, "new": 7}, 2, "repeats the key"),
    ):
        found = rows(GOOD, bad)
        assert found and all(f["code"] == "malformed_sample" and f["row"] == row for f in found), bad
        assert any(reason in f["reason"] for f in found) and found[0]["evidence_id"].startswith("E")
    [apart] = rows(GOOD, {"key": "b", "old": 1, "new": 2})
    assert (apart["code"], apart["row"], apart["reason"]) == ("sample_mismatch", 2, "1 is not 2")

    def rules(before: Any, now: Any) -> list[dict[str, Any]]:
        def change(old: Any, new: Any) -> None:
            old["fields"][0]["business_rules"], new["fields"][0]["business_rules"] = before, now

        return altered(package, change)

    assert rules({"includes": [1, 2]}, {"includes": [2, 1.0]}) == []
    [nested] = rules({"returns": {"sign": "+"}}, {"returns": {"sign": "-"}})
    assert (nested["code"], nested["field"]) == ("nested_rule", "business_rules.returns.sign")

    def note(text: str) -> list[str]:
        return [f["code"] for f in altered(package, lambda _, new: new.update(migration_note=text))]

    assert note(CONFLICT) == ["note_contradiction"]
    assert note("Both amounts are in cents, but the former is per parcel and the latter per shipment.")
    assert note("Both fields use USD cents, with a polarity reversal for returned items.") == [
        "note_exception"
    ]
    assert note("Both fields use USD cents and exclude freight.") == []


def test_the_scorer_rejects_withheld_advice_that_still_shows_an_edit(lab: Lab) -> None:
    package = copy.deepcopy(lab.investigate(example("scorer-status"), "scorer-status").package)
    package["recommendation"]["status"] = "withheld_pending_evidence"
    codes = {f["code"] for f in strict_evidence(package)["edit_findings"]}
    assert {"withheld_with_edit", "withheld_high"} <= codes
    failed = copy.deepcopy(lab.investigate(example("scorer-failed"), "scorer-failed").package)
    failed["recommendation"]["validation_status"]["state"] = "failed"
    assert "failed_validation" in {f["code"] for f in strict_evidence(failed)["edit_findings"]}


def test_the_five_outcomes_of_a_check_stay_apart() -> None:
    states = {
        status: validation_of(Rehearsal(status=status, summary=f"{status}."))
        for status in ("confirmed", "runs", "fails", "differs", "not_reproduced", "unavailable")
    }
    assert {k: (v.state, v.complete) for k, v in states.items()} == {
        "confirmed": ("passed", True),
        "runs": ("passed", True),
        "fails": ("failed", False),
        "differs": ("failed", False),
        "not_reproduced": ("unavailable", False),
        "unavailable": ("unavailable", False),
    }
    skipped = validation_of(Rehearsal(status="unavailable", summary="No time was left."), skipped=True)
    assert (skipped.state, skipped.required, skipped.complete) == ("skipped", True, False)
    other = validation_of(None)
    assert (other.state, other.required, other.complete) == ("inapplicable", False, True)


def test_a_rehearsal_that_could_not_run_leaves_the_validation_open(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = Rehearsal(status="unavailable", summary="The change could not be rehearsed: no engine.")
    monkeypatch.setattr("tracer.worker.stages.recommend.rehearse", lambda fc, change: left)
    seen = lab.investigate(example("untried"), "untried")
    assert seen.advice["proposed_change"] is not None
    assert seen.advice["validation_status"]["state"] == "unavailable"
    tried = premise(seen, "rehearsed")
    assert (tried["result"], tried["stage"]) == ("unavailable", "before_applying")
    assert tried["needed"] in seen.advice["prerequisites"]
    assert "Validation of the change: unavailable" in seen.surfaces["report.md"]
    assert "could not be rehearsed: no engine" in seen.surfaces["report.html"]
    assert "validation is incomplete" in str(validation_gap(seen.package))


def test_a_rehearsal_without_time_is_skipped_and_says_so(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tracer.worker.stages.recommend.LEAST_LEFT_S", 10**9)
    seen = lab.investigate(example("no-time"), "no-time")
    assert seen.advice["validation_status"]["state"] == "skipped"
    assert premise(seen, "rehearsed")["result"] == "skipped"
    assert validation_gap(seen.package)


async def test_an_unfinished_validation_blocks_approval_but_not_the_other_decisions(
    tmp_path: Path,
    api_db: Engine,
    migrator_engine: Engine,
    gateway_db: Engine,
    worker_db: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tracer.api.routes_packages as routes

    content = await published(tmp_path, migrator_engine, gateway_db, worker_db)
    assert content["recommendation"]["validation_status"]["state"] == "passed"
    stored = routes.load_package

    def untried(connection: Connection, incident_id: str, revision: int) -> dict[str, Any]:
        package = json.loads(json.dumps(stored(connection, incident_id, revision)))
        package["recommendation"]["validation_status"] = {
            "check": "rehearsal",
            "state": "unavailable",
            "required": True,
            "complete": False,
            "finding": "The change could not be rehearsed.",
            "needed": None,
        }
        return package

    ensure_reviewer(api_db, "rita", "correct horse", "reviewer")
    url = f"/api/v1/incidents/{content['identity']['incident_id']}/packages/1/review"
    with TestClient(create_app(make_settings(tmp_path), api_db)) as client:
        csrf = login(client)
        monkeypatch.setattr(routes, "load_package", untried)
        refused = client.post(url, json=body(content, "key-untried-0001"), headers=csrf)
        assert refused.status_code == 422 and "validation is incomplete" in refused.json()["detail"]
        more = body(
            content, "key-untried-0002", "request_more", question="Can the owner run it on one batch?"
        )
        assert client.post(url, json=more, headers=csrf).status_code == 200


@pytest.mark.parametrize("label", ["complete", "ownerless"])
def test_a_proposal_names_its_owner_reach_replay_risk_and_recovery(lab: Lab, label: str) -> None:
    files = example(label)
    if label == "ownerless":
        for asset in files["catalog.json"]["assets"]:
            asset.pop("owner", None)
    seen = lab.investigate(files, label)
    advice = seen.advice
    assert advice["proposed_change"] is not None
    if label == "ownerless":
        assert advice["owner"] is None
        assert premise(seen, "names_owner")["stage"] == "before_applying"
        assert any("names the owner" in p for p in advice["prerequisites"])
    else:
        assert advice["owner"]
    assert advice["exposure"]["assets"] and advice["affected_components"]
    assert any("duplicate" in risk for risk in advice["risks"])
    assert "reconciliation fails" in advice["rollback"] and "last verified output" in advice["rollback"]
    assert {c["stage"] for c in advice["acceptance"]} == {"before", "after"}
    assert advice["stop_conditions"]


def test_nested_rules_are_masked_like_any_other_source_text(lab: Lab) -> None:
    files = example("masked-rules")
    old, new = files["contracts.json"]["contracts"]
    for contract in (old, new):
        contract["business_rules"] = {"contact": "maria.lopez@example.com"}
        contract["fields"][0]["business_rules"] = {"contact": "maria.lopez@example.com"}
    seen = lab.investigate(files, "masked-rules")
    assert all("maria.lopez" not in text for text in seen.surfaces.values())
    assert seen.advice["proposed_change"] is None
