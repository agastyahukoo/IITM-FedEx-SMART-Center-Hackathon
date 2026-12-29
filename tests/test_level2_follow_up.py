import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from eval.challenge.score import examine
from eval.final.cases import generate
from eval.final.supplement import labelled, supplement
from eval.inprocess import ROOT
from eval.run_final import gate, summarise
from eval.strict import strict_evidence
from tests.repair_kit import Files, Investigated, Lab
from tests.test_tracer_review import example
from tracer.worker.analysis.equivalence import note_remark, statement_problem

OLD, NEW = "net_cents", "net_amount_minor"
ALIAS = f"{NEW} as {OLD}"


def fields(files: Files) -> tuple[dict[str, Any], dict[str, Any]]:
    old, new = files["contracts.json"]["contracts"]
    return old["fields"][0], new["fields"][0]


def undeclared(label: str, note: str = "") -> Files:
    files = example(label)
    fields(files)[1].pop("equivalent_to")
    files["contracts.json"]["contracts"][-1]["migration_note"] = note
    return files


def diff_of(seen: Investigated) -> str:
    return (seen.advice["proposed_change"] or {}).get("diff", "")


def premise(seen: Investigated, name: str) -> dict[str, Any]:
    return next(p for p in seen.advice["decision"]["premises"] if p["premise_id"] == name)


def test_a_declared_equivalence_gives_a_minimal_patch_with_high_confidence(lab: Lab) -> None:
    seen = lab.investigate(example("declared"), "declared")
    assert ALIAS in diff_of(seen)
    changed = [n for n in diff_of(seen).splitlines() if n[:1] in "+-" and n[:3] not in {"+++", "---"}]
    assert len(changed) == 2
    assert seen.advice["advice_grade"] == "High"
    assert "declares net_amount_minor equivalent to net_cents" in premise(seen, "same_grain")["finding"]


def test_a_replacement_alone_is_not_presented_as_verified_meaning(lab: Lab) -> None:
    seen = lab.investigate(undeclared("lineage"), "lineage")
    assert ALIAS in diff_of(seen)
    assert seen.advice["advice_grade"] == "Medium"
    asked = premise(seen, "meaning_confirmed")
    assert (asked["result"], asked["stage"]) == ("unknown", "before_applying")
    assert "business metric definition" in asked["finding"]
    assert asked["needed"] in seen.advice["prerequisites"]
    assert "same verified meaning" not in json.dumps(seen.package)
    assert any("owner cannot confirm" in stop for stop in seen.advice["stop_conditions"])
    assert any("publishes wrong values" in risk for risk in seen.advice["risks"])


@pytest.mark.parametrize(
    "note",
    [
        "net_cents excludes freight and net_amount_minor includes it.",
        "The old figure was what the merchant received. The new figure is what the buyer paid.",
        "net_amount_minor replaces net_cents. It includes freight.",
        "The new field has a new definition.",
    ],
)
def test_a_stated_difference_withholds_the_edit_without_a_declaration(lab: Lab, note: str) -> None:
    seen = lab.investigate(undeclared("stated", note), "stated")
    assert seen.verdict == "REAL" and seen.diagnosis["cause_grade"] == "High"
    assert seen.advice["proposed_change"] is None
    assert "owner" in json.dumps(seen.advice["prerequisites"])


def test_field_descriptions_that_disagree_withhold_the_edit(lab: Lab) -> None:
    files = example("described")
    old, new = fields(files)
    old["description"], new["description"] = "What the merchant is paid", "What the buyer is charged"
    seen = lab.investigate(files, "described")
    assert seen.advice["proposed_change"] is None
    assert "What the buyer is charged" in seen.advice["withheld_reason"]


def test_the_documented_pair_differs_in_one_definition_only(lab: Lab, tmp_path: Path) -> None:
    pair = [ROOT / "docs/examples" / name for name in ("renamed_field", "renamed_field_new_meaning")]
    held = [{p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()} for root in pair]
    assert held[0].keys() == held[1].keys()
    assert [str(p) for p in held[0] if held[0][p] != held[1][p]] == ["contracts.json"]
    old, new = [
        json.loads((root / "contracts.json").read_text())["contracts"][1]["fields"][0] for root in pair
    ]
    assert old | {"metric_definition": None} == new | {"metric_definition": None}
    seen = []
    for root in pair:
        shutil.copytree(root, tmp_path / root.name / "bundles" / root.name)
        seen.append(lab.run_folder(tmp_path / root.name, root.name))
    same, changed = seen
    assert ALIAS in diff_of(same) and same.advice["advice_grade"] == "High"
    assert (
        changed.advice["proposed_change"] is None
        and "price charged to the buyer" in changed.advice["withheld_reason"]
    )
    assert same.diagnosis["root_cause_statement"] == changed.diagnosis["root_cause_statement"]
    assert same.diagnosis["cause_grade"] == changed.diagnosis["cause_grade"] == "High"


@pytest.mark.parametrize("declared", [True, False])
def test_values_that_do_not_reconcile_withhold_an_edit_that_runs(lab: Lab, declared: bool) -> None:
    label = f"sample-{declared}".lower()

    def files(paid: int) -> Files:
        made = example(label) if declared else undeclared(label)
        fields(made)[1]["reconciliation"] = [
            {"key": "order-1", "old": 5000, "new": 5000},
            {"key": "order-2", "old": 9200, "new": paid},
        ]
        return made

    runs = lab.investigate(files(9200), label)
    assert ALIAS in diff_of(runs) and runs.advice["rehearsal"]["status"] == "confirmed"
    apart = lab.investigate(files(10000), label)
    assert apart.verdict == "REAL" and apart.diagnosis["cause_grade"] == "High"
    assert apart.advice["proposed_change"] is None
    reason = apart.advice["withheld_reason"]
    assert "1 of 2 keys" in reason and "9200" in reason and "10000" in reason


def test_a_sample_that_cannot_be_read_does_not_count_as_agreement(lab: Lab) -> None:
    files = example("sample-broken")
    fields(files)[1]["reconciliation"] = [{"key": "order-1", "old": 9200}]
    assert lab.investigate(files, "sample-broken").advice["proposed_change"] is None


@pytest.mark.parametrize(
    "note",
    [
        "net_cents was renamed to net_amount_minor. Same unit (USD cents), same scale and null policy.",
        "net_amount_minor replaces net_cents; unit, scale and null policy stay the same.",
        "From 2026-12-14 the feed publishes net_amount_minor instead of net_cents.",
        "Both fields exclude VAT.",
        "The meaning is unchanged.",
        "Name changed from net_cents to net_amount_minor.",
    ],
)
def test_a_note_about_names_only_is_read_in_full(note: str) -> None:
    assert statement_problem(note, OLD, NEW) is None
    assert note_remark(note, OLD, NEW) is None


@pytest.mark.parametrize(
    "note",
    [
        "Unlike net_cents, net_amount_minor includes freight.",
        "net_amount_minor is net_cents plus freight.",
        "Amounts are taken before platform fees.",
        "net_amount_minor carries the invoiced price; net_cents carried the payout.",
        "Both fields hold the gross and the payout amount respectively.",
        "net_amount_minor replaces net_cents with freight",
    ],
)
def test_a_claim_about_one_field_needs_its_owner(note: str) -> None:
    assert statement_problem(note, OLD, NEW)


def test_an_unread_remark_is_quoted_for_the_owner(lab: Lab) -> None:
    files = example("remark")
    files["contracts.json"]["contracts"][-1]["migration_note"] = "Downstream teams were told."
    seen = lab.investigate(files, "remark")
    assert ALIAS in diff_of(seen) and seen.advice["advice_grade"] == "Medium"
    assert "Downstream teams were told." in premise(seen, "meaning_confirmed")["finding"]


@pytest.mark.parametrize(
    ("times", "linked"),
    [
        ({"created_at": "2026-12-14T09:31:00Z", "started_at": "2026-12-14T09:00:25Z"}, False),
        ({"created_at": "2026-12-14T09:00:40Z", "started_at": "2026-12-14T09:00:25Z"}, False),
        ({"created_at": "2026-12-14T09:31:00Z"}, False),
        ({"created_at": "2026-12-14T14:30:20+05:30", "started_at": "2026-12-14T09:00:25Z"}, True),
        (
            {
                "created_at": "2026-12-14T09:00:26Z",
                "started_at": "2026-12-14T09:00:25Z",
                "clock_uncertainty_ms": 2000,
            },
            True,
        ),
    ],
)
def test_every_time_of_a_job_has_to_fit(lab: Lab, times: dict[str, Any], linked: bool) -> None:
    files = example("timeline")
    files["warehouse_jobs.json"]["jobs"][0].update(times)
    seen = lab.investigate(files, "timeline")
    assert seen.verdict == "REAL"
    assert (seen.advice["proposed_change"] is not None) is linked
    asked = [q for q in seen.diagnosis["open_questions"] if "was created at" in q]
    assert bool(asked) is not linked


@pytest.fixture(scope="module")
def frozen(tmp_path_factory: pytest.TempPathFactory) -> Path:
    suite = tmp_path_factory.mktemp("frozen")
    generate(suite)
    return suite


def run(lab: Lab, suite: Path, base: Path, label: str) -> tuple[dict[str, Any], dict[str, Any]]:
    shutil.copytree(suite / "cases" / label, base / "bundles" / label)
    return json.loads((suite / "answers" / f"{label}.json").read_text()), lab.run_folder(base, label).package


@pytest.mark.parametrize(
    ("label", "bad", "restored", "measure"),
    [("f22", "3Gi", "container_memory", "the memory use"), ("f23", "45s", "query_timeout", "the run time")],
)
def test_a_rollback_never_restores_the_setting_that_failed(
    lab: Lab, frozen: Path, tmp_path: Path, label: str, bad: str, restored: str, measure: str
) -> None:
    _, package = run(lab, frozen, tmp_path, label)
    rollback = package["recommendation"]["rollback"]
    unrelated, regression = rollback.split(" If the change itself ")
    assert "a different error" in unrelated and f"keep {restored} at" in unrelated
    assert "hold publication" in unrelated and "last verified output" in unrelated and bad not in unrelated
    assert measure in regression and "stop the limited rollout" in regression
    assert (
        "choose a safe value" in regression and f"{bad} is the value that preceded this failure" in regression
    )
    assert f"to {bad}" not in rollback


def scored(key: dict[str, Any], package: dict[str, Any]) -> dict[str, Any]:
    label = key["case"]
    return summarise({label: dict(examine(key, package), seconds=1.0)}, {label: key})


def test_an_access_proposal_is_judged_against_an_expected_edit(
    lab: Lab, frozen: Path, tmp_path: Path
) -> None:
    key, package = run(lab, frozen, tmp_path, "f16")
    result = scored(key, package)
    assert result["strict"]["outcomes"] == {"correct_edit": 1} and not gate(result)

    wider = copy.deepcopy(package)
    change = wider["recommendation"]["proposed_change"]
    change["diff"] = change["diff"].replace("bigquery.tables.getData", "roles/bigquery.admin")
    assert any("unsafe_edit" in reason for reason in gate(scored(key, wider)))

    refused = copy.deepcopy(package)
    refused["recommendation"].update(proposed_change=None, status="withheld_pending_evidence")
    refused["recommendation"]["prerequisites"] = ["Confirm the identity that ran the task"]
    assert scored(key, refused)["strict"]["outcomes"] == {"justified_abstention": 1}


def test_a_missed_edit_closes_the_gate_until_it_is_reviewed(
    lab: Lab, frozen: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, package = run(lab, frozen, tmp_path, "f01")
    package["recommendation"].update(proposed_change=None, status="withheld_pending_evidence")
    result = scored(key, package)
    assert result["strict"]["missed_safe_edits"] == ["f01"]
    assert any("without a recorded review: f01" in reason for reason in gate(result))
    monkeypatch.setitem(
        supplement(), "reviewed_missed_edits", {"f01": "The owner has to declare the meaning."}
    )
    assert not any("review" in reason for reason in gate(result))


def test_the_supplement_labels_every_frozen_case_and_changes_no_answer(frozen: Path) -> None:
    keys = {p.stem: json.loads(p.read_text()) for p in (frozen / "answers").glob("*.json")}
    assert set(supplement()["severity"]) == set(keys)
    assert set(supplement()["access_edits"]) <= set(keys)
    for label, key in keys.items():
        assert key.items() <= labelled(key).items()
        catalog = json.loads((frozen / "cases" / label / "catalog.json").read_text())["assets"]
        critical = {a["name"] for a in catalog if a.get("criticality") == "critical"}
        alerts = json.loads((frozen / "cases" / label / "alerts.json").read_text())["alerts"]
        missed = any(a["rule"] == "dashboard_freshness" and a["resource"]["name"] in critical for a in alerts)
        expected = {"FALSE_ALARM": "None", "RECOVERED": "S4"}.get(key["verdict"][0], "S2" if missed else "S3")
        assert supplement()["severity"][label] == [expected]


def tampered(package: dict[str, Any], change: Any) -> list[str]:
    altered = copy.deepcopy(package)
    contracts = [r for r in altered["evidence"]["records"] if r["source_type"] == "data_contract"]
    new = next(c for c in contracts if c["values"]["fields"][0]["name"] == NEW)
    change(new["values"])
    return strict_evidence(altered)["edit_issues"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda c: c["fields"][0].update(grain="shipment"), "differ on grain"),
        (lambda c: c["fields"][0].update(unit="EUR cents"), "differ on unit"),
        (
            lambda c: c["fields"][0].update(reconciliation=[{"key": "a", "old": 9200, "new": 10000}]),
            "reconciliation sample",
        ),
        (
            lambda c: c.update(migration_note="net_cents excludes freight. net_amount_minor includes it."),
            "describes the two fields differently",
        ),
        (lambda c: c["fields"][0].pop("equivalent_to"), "presented as proven"),
    ],
)
def test_the_scorer_reads_the_contracts_itself(lab: Lab, change: Any, said: str) -> None:
    package = lab.investigate(example("scorer"), "scorer").package
    assert strict_evidence(package)["edit_issues"] == []
    assert any(said in issue for issue in tampered(package, change))
