from typing import Any

import pytest

from eval.generator.scenarios import Scenario, build
from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for

DAY = "2026-12-14"
PAYROLL = "harbor-wages-api"
GENUINE = "dep-4411"

Row = dict[str, Any]


def deployments(files: Files) -> list[Row]:
    rows: list[Row] = files["deployments.json"]["deployments"]
    return rows


def genuine(files: Files) -> Row:
    return next(d for d in deployments(files) if d["deploy_id"] == GENUINE)


def without_genuine(files: Files) -> None:
    deployments(files).remove(genuine(files))


def release(ref: str, target: str, release_of: str, at: str = "08:56:00Z", **more: Any) -> Row:
    row = {"deploy_id": ref, "target": target, "kind": "producer", "revision": release_of}
    return row | {"deployed_at": f"{DAY}T{at}", "summary": "routine release"} | more


def payroll(**more: Any) -> Row:
    said = {"summary": f"round {HARBOR.old_field} in payslips"}
    return release("dep-9001", PAYROLL, "v9.2.1", **(said | more))


def manifest(files: Files, batch: str) -> Row:
    rows = files["batch_manifests.json"]["manifests"]
    return next(m for m in rows if m["batch"] == f"{DAY}T{batch}Z")


def triggers(seen: Investigated) -> list[str]:
    return [
        str(r["values"].get("deploy_id"))
        for r in seen.cited("initiated")
        if r["source_type"] == "deployment_event"
    ]


def used(seen: Investigated) -> set[str]:
    ids = {i for c in seen.diagnosis["claims"] for i in c["supporting_ids"] if i.startswith("E")}
    return {
        str(seen.record(i)["values"].get("deploy_id"))
        for i in ids
        if seen.record(i)["source_type"] == "deployment_event"
    }


def reader_break_is_explained(seen: Investigated) -> None:
    assert seen.verdict == "REAL" and seen.diagnosis["failure_class"] == "schema_contract"
    assert seen.diagnosis["cause_grade"] in {"High", "Medium"}
    assert HARBOR.old_field in seen.diagnosis["root_cause_statement"]
    assert any(r["source_type"] == "schema_snapshot" for r in seen.cited("caused"))


def trigger_is_unknown(seen: Investigated, *needed: str) -> None:
    assert not triggers(seen) and seen.diagnosis["cause_grade"] != "High"
    said = seen.diagnosis["root_cause_statement"]
    assert "not established" in said.lower() or "not confirmed" in said.lower()
    everything = " ".join(
        [said, *seen.diagnosis["open_questions"], *map(str, seen.diagnosis["missing_checks"])]
    )
    for text in needed:
        assert text in everything
        assert text in seen.surfaces["report.html"]


@pytest.mark.parametrize("kind", ["producer", "service", "code", "schema"])
@pytest.mark.parametrize("field", ["old_field", "new_field"])
def test_an_unrelated_release_that_names_the_field_is_no_trigger(lab: Lab, kind: str, field: str) -> None:
    def change(files: Files) -> None:
        without_genuine(files)
        deployments(files).append(payroll(kind=kind, summary=f"round {getattr(HARBOR, field)} in payslips"))

    seen = lab.investigate(files_for("contract_drift", "payroll-decoy", change), "payroll-decoy")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, HARBOR.producer, HARBOR.new_producer_rev)
    assert used(seen) & {"dep-9001"} == set()
    assert PAYROLL not in seen.diagnosis["root_cause_statement"]


def test_the_matching_release_of_the_producer_is_the_trigger(lab: Lab) -> None:
    seen = lab.investigate(files_for("contract_drift", "genuine-release"), "genuine-release")
    reader_break_is_explained(seen)
    assert triggers(seen) == [GENUINE] and seen.diagnosis["cause_grade"] == "High"

    cited = seen.cited("initiated")
    assert any(r["source_type"] == "batch_manifest" for r in cited)
    assert all(c["status"] == "established" for c in seen.claims("initiated"))


@pytest.mark.parametrize("first", [True, False])
def test_a_competing_release_changes_nothing(lab: Lab, first: bool) -> None:
    def change(files: Files) -> None:
        deployments(files).insert(0 if first else len(deployments(files)), payroll(at="08:58:00Z"))

    seen = lab.investigate(files_for("contract_drift", "competing-release", change), "competing-release")
    reader_break_is_explained(seen)
    assert triggers(seen) == [GENUINE] and seen.diagnosis["cause_grade"] == "High"


def test_an_unrelated_release_with_the_same_revision_text_is_no_trigger(lab: Lab) -> None:
    def change(files: Files) -> None:
        without_genuine(files)
        deployments(files).append(payroll(revision=HARBOR.new_producer_rev))
        files["catalog.json"]["assets"].append({"name": PAYROLL, "type": "service"})

    seen = lab.investigate(files_for("contract_drift", "same-tag", change), "same-tag")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, HARBOR.producer)


def test_a_release_whose_revision_did_not_write_the_batch_is_no_trigger(lab: Lab) -> None:
    def change(files: Files) -> None:
        genuine(files).update(revision="v5.2.9", summary=f"rename {HARBOR.old_field} to {HARBOR.new_field}")

    seen = lab.investigate(files_for("contract_drift", "other-revision", change), "other-revision")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, HARBOR.new_producer_rev)


def test_a_release_that_already_wrote_the_healthy_batch_is_no_trigger(lab: Lab) -> None:
    def change(files: Files) -> None:
        manifest(files, "08:30:00")["producer_revision"] = HARBOR.new_producer_rev

    seen = lab.investigate(files_for("contract_drift", "already-running", change), "already-running")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen)


def test_a_release_of_another_environment_is_no_trigger(lab: Lab) -> None:
    def change(files: Files, environment: str) -> None:
        genuine(files)["environment"] = environment

    other = files_for("contract_drift", "other-release", lambda f: change(f, "staging"))
    seen = lab.investigate(other, "other-release")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, "1 belongs to another environment", "no environment in a source that mixes them")
    assert "staging" not in seen.surfaces["report.html"]
    same = files_for("contract_drift", "production-release", lambda f: change(f, "production"))
    assert triggers(lab.investigate(same, "production-release")) == [GENUINE]


def test_a_release_after_the_batch_was_sealed_is_no_trigger(lab: Lab) -> None:

    def change(files: Files) -> None:
        genuine(files)["deployed_at"] = f"{DAY}T09:01:10Z"
        manifest(files, "09:00:00").pop("producer_revision")

    seen = lab.investigate(files_for("contract_drift", "too-late", change), "too-late")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen)


def test_without_a_lineage_record_the_release_stays_a_question(lab: Lab) -> None:
    def change(files: Files) -> None:
        edges = files["lineage.json"]["edges"]
        files["lineage.json"]["edges"] = [e for e in edges if e["from"] != HARBOR.producer]

    seen = lab.investigate(files_for("contract_drift", "no-lineage", change), "no-lineage")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, HARBOR.producer, "lineage")


def test_an_unverified_lineage_record_does_not_link_a_release(lab: Lab) -> None:
    def change(files: Files) -> None:
        for edge in files["lineage.json"]["edges"]:
            if edge["from"] == HARBOR.producer:
                edge["verified"] = False

    seen = lab.investigate(files_for("contract_drift", "loose-lineage", change), "loose-lineage")
    trigger_is_unknown(seen, HARBOR.producer)


def test_a_linked_release_is_only_likely_when_no_record_says_what_wrote_the_batch(lab: Lab) -> None:
    def change(files: Files) -> None:
        genuine(files)["summary"] = f"rename {HARBOR.old_field} to {HARBOR.new_field}"
        for batch in ("08:30:00", "09:00:00"):
            manifest(files, batch).pop("producer_revision")

    seen = lab.investigate(files_for("contract_drift", "no-revision", change), "no-revision")
    reader_break_is_explained(seen)
    assert triggers(seen) == [GENUINE] and seen.diagnosis["cause_grade"] == "Medium"
    assert [c["status"] for c in seen.claims("initiated")] == ["inferred"]


def test_a_linked_release_with_nothing_that_ties_it_to_the_field_stays_a_question(lab: Lab) -> None:
    def change(files: Files) -> None:
        genuine(files)["summary"] = "refresh the logo"
        for batch in ("08:30:00", "09:00:00"):
            manifest(files, batch).pop("producer_revision")

    seen = lab.investigate(files_for("contract_drift", "logo-release", change), "logo-release")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, HARBOR.producer)


def test_two_releases_between_the_batches_are_both_named_and_neither_is_proven(lab: Lab) -> None:
    def change(files: Files) -> None:
        earlier = release(
            "dep-4410", HARBOR.producer, "v5.2.9", "08:44:00Z", summary="tidy the event builder"
        )
        genuine(files)["summary"] = "raise the log level"
        deployments(files).append(earlier)

    seen = lab.investigate(files_for("contract_drift", "two-releases", change), "two-releases")
    reader_break_is_explained(seen)
    assert sorted(triggers(seen)) == ["dep-4410", GENUINE] and seen.diagnosis["cause_grade"] == "Medium"
    assert [c["status"] for c in seen.claims("initiated")] == ["inferred"]


def test_no_release_record_at_all_says_which_one_is_missing(lab: Lab) -> None:
    seen = lab.investigate(files_for("contract_drift", "no-release", without_genuine), "no-release")
    reader_break_is_explained(seen)
    trigger_is_unknown(seen, HARBOR.producer, HARBOR.new_producer_rev)


def kind_case(kind: str, name: str, **change: Any) -> Files:
    files = build(Scenario(name, mode="plain", names=HARBOR, kind=kind))
    deployments(files)[-1].update(change)
    return files


@pytest.mark.parametrize(
    ("kind", "deploy_id"),
    [("if_memory", "dep-4510"), ("fw_trace", "dep-4520"), ("au_iam", None)],
)
def test_every_kind_of_change_must_be_of_the_failing_environment(
    lab: Lab, kind: str, deploy_id: str | None
) -> None:
    files = kind_case(kind, f"{kind}-here")
    ref = deployments(files)[-1]["deploy_id"]
    assert deploy_id in {None, ref}
    assert triggers(lab.investigate(files, f"{kind}-here")) == [ref]
    seen = lab.investigate(kind_case(kind, f"{kind}-there", environment="staging"), f"{kind}-there")

    assert seen.verdict == "REAL" and not triggers(seen) and ref not in used(seen)
    assert ref not in seen.diagnosis["root_cause_statement"]


def test_the_model_cannot_name_an_unlinked_release_as_the_trigger(lab: Lab) -> None:
    def change(files: Files) -> None:
        without_genuine(files)
        deployments(files).append(payroll())

    files = files_for("contract_drift", "model-decoy", change)
    plain = lab.investigate(files, "model-decoy")
    [decoy] = [r for r in plain.records("deployment_event") if r["values"].get("deploy_id") == "dep-9001"]
    proposal = {
        "claims": [
            {
                "subject": PAYROLL,
                "relation": relation,
                "object": f"removal of {HARBOR.old_field}",
                "kind": "inferred",
                "supporting_ids": [decoy["evidence_id"]],
            }
            for relation in ("initiated", "caused")
        ],
        "proposed_grade": "High",
    }
    model = RoleScriptedClient({"diagnostician": [proposal]})
    seen = lab.investigate(files, "model-decoy", model)
    assert "diagnostician" in model.roles
    [role] = [r for r in seen.package["ai_contribution"]["roles"] if r["role"] == "diagnostician"]
    assert role["rejected"] == 2 and role["accepted"] == 0
    trigger_is_unknown(seen, HARBOR.new_producer_rev)
    assert "dep-9001" not in used(seen)
