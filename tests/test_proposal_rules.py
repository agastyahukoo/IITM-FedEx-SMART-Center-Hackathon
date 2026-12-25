import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from tests.fakes import RoleScriptedClient
from tests.repair_kit import Files, Investigated, Lab
from tests.test_temporary_playbook import playbook_dir
from tests.test_worker_e2e import run_case
from tracer.domain.package import ApprovalPackage
from tracer.domain.reasoning import RecommendationStatus
from tracer.gateway.sanitise.text import WITHHELD
from tracer.playbooks.registry import PlaybookError, PlaybookRegistry
from tracer.worker.analysis.eligibility import side_of
from tracer.worker.stages.prepare import PackageRejected, check_citations, readable_advice

ROOT = Path(__file__).resolve().parent.parent
BLIND = ROOT / "eval/blind/bundles"
EDIT_WORDS = ("put back", "read the new field", "restore the", "back to")


def files_of(name: str, root: Path = BLIND) -> Files:
    found: Files = {}
    for path in sorted(p for p in (root / name).rglob("*") if p.is_file()):
        text = path.read_text()
        key = str(path.relative_to(root / name))
        if path.suffix == ".json":
            found[key] = json.loads(text)
        elif path.suffix == ".jsonl":
            found[key] = [json.loads(line) for line in text.splitlines() if line]
        else:
            found[key] = text
    return found


def deployments(files: Files) -> list[dict[str, Any]]:
    return files["deployments.json"]["deployments"]


def failing(files: Files) -> tuple[dict[str, Any], dict[str, Any]]:
    run = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
    job = next(j for j in files["warehouse_jobs.json"]["jobs"] if j["job_id"] == run.get("warehouse_job_id"))
    return run, job


def premises(seen: Investigated) -> dict[str, str]:
    return {p["premise_id"]: p["result"] for p in seen.advice["decision"]["premises"]}


def assert_withheld(seen: Investigated) -> None:
    rec = seen.advice
    assert rec["status"] == "withheld_pending_evidence", rec["description"]
    assert rec["proposed_change"] is None and rec["before_after"] is None
    assert not any(words in rec["description"].lower() for words in EDIT_WORDS), rec["description"]
    assert rec["decision"]["outcome"] == "withheld" and rec["decision"]["reasons"]
    assert rec["prerequisites"], "a withheld change names what is missing"


def with_report(name: str, extra: str) -> Files:
    """The query of a release that broke a report, with a second edit far from the failing line."""
    files = files_of(name)
    for key in [k for k in files if k.startswith("repo/") and k.endswith(".sql")]:
        revision = key.split("/")[2]
        tail = extra if revision == "d3adb1e" else extra.replace("'eu-2'", "'eu-1'")
        files[key] = files[key].rstrip("\n") + tail
    return files


SECOND_STATEMENT = "\n;\n\n\n\n\nselect depot_id\nfrom cedar_depots\nwhere area = 'eu-2'\n"


def test_only_the_edit_the_failure_points_to_is_undone(lab: Lab) -> None:
    seen = lab.investigate(with_report("sq_syntax_error", SECOND_STATEMENT), "sq_syntax_error")
    change = seen.advice["proposed_change"]
    assert change is not None, seen.advice["description"]
    assert "kwh >= 0" in change["diff"] and "eu-1" not in change["diff"] and "eu-2" not in change["diff"]
    assert "its other edits stay" in seen.advice["description"]
    expected, touched = side_of(change["diff"])
    assert set(touched) <= set(expected) and max(touched) <= 6


def test_an_error_without_a_line_ties_no_edit_to_the_failure(lab: Lab) -> None:
    files = with_report("sq_syntax_error", SECOND_STATEMENT)
    run, job = failing(files)
    run["error"] = job["error"]["message"] = "Syntax error in the submitted statement"
    job["error"].pop("line")
    seen = lab.investigate(files, "sq_syntax_error")
    rec = seen.advice
    assert rec["proposed_change"] is None and rec["before_after"] is None
    assert not any(words in rec["description"].lower() for words in EDIT_WORDS), rec["description"]
    assert "d3adb1e" in rec["description"]


def test_a_later_release_of_the_same_file_withdraws_the_edit(lab: Lab) -> None:
    files = files_of("sq_syntax_error")
    later = deployments(files)[0] | {
        "deploy_id": "chg-302",
        "revision": "ab12cd3",
        "previous_revision": "d3adb1e",
        "deployed_at": "2026-12-08T06:20:00Z",
        "summary": "follow-up",
    }
    deployments(files).append(later)
    seen = lab.investigate(files, "sq_syntax_error")
    assert_withheld(seen)
    assert premises(seen)["still_current"] == "contradicted"


def test_a_setting_keeps_its_resource_when_another_deployment_names_the_file(lab: Lab) -> None:
    files = files_of("if_timeout_lowered")
    [change] = deployments(files)
    deployments(files).append(
        change
        | {
            "deploy_id": "chg-288",
            "target": "slate_batch_dag",
            "repo": "slate-config",
            "files": ["deploy/slate.yaml"],
            "previous_value": "900",
            "new_value": "300",
        }
    )
    seen = lab.investigate(files, "if_timeout_lowered")
    proposed = seen.advice["proposed_change"]
    assert proposed is not None, seen.advice["withheld_reason"]
    assert (proposed["resource"], proposed["file"]) == (change["target"], None)
    assert "3600" in proposed["diff"] and "slate" not in json.dumps(seen.advice)


def test_a_second_record_of_the_same_change_may_name_the_file(lab: Lab) -> None:
    files = files_of("if_timeout_lowered")
    [change] = deployments(files)
    twin = change | {"kind": "config", "repo": "coral-config", "files": ["dags/coral.yaml"]}
    deployments(files).append(twin | {"deploy_id": "chg-301b"})
    seen = lab.investigate(files, "if_timeout_lowered")
    proposed = seen.advice["proposed_change"]
    assert proposed is not None, seen.advice["withheld_reason"]
    assert (proposed["repository"], proposed["file"]) == ("coral-config", "dags/coral.yaml")


def test_a_value_that_was_already_set_back_is_not_proposed_again(lab: Lab) -> None:
    files = files_of("if_timeout_lowered")
    [change] = deployments(files)
    deployments(files).append(
        change
        | {
            "deploy_id": "chg-309",
            "deployed_at": "2026-12-08T06:25:00Z",
            "previous_value": change["new_value"],
            "new_value": change["previous_value"],
        }
    )
    seen = lab.investigate(files, "if_timeout_lowered")
    assert_withheld(seen)
    assert premises(seen)["still_current"] == "contradicted"


@pytest.mark.parametrize("role", ["roles/owner", "roles/storage.admin"])
def test_a_removed_administrator_role_is_never_restored(lab: Lab, role: str) -> None:
    files = files_of("au_bucket_role_removed")
    deployments(files)[0]["permission"] = role
    seen = lab.investigate(files, "au_bucket_role_removed")
    assert seen.advice["proposed_change"] is None
    assert role not in seen.advice["description"] or seen.advice["status"] == "withheld_pending_evidence"


def test_every_proposal_states_what_decided_it_and_what_a_person_still_confirms(lab: Lab) -> None:
    seen = lab.investigate(files_of("golden_documented", ROOT / "eval/cases"), "golden_documented")
    decision = seen.advice["decision"]
    assert decision["outcome"] == "proposed" and decision["playbook"].startswith("schema_contract")
    held = [p for p in decision["premises"] if p["stage"] == "before_proposing"]
    assert held and all(
        p["result"] == "supported" and p["evidence_ids"] for p in held if "same_" in p["premise_id"]
    )
    assert {"cause_supported", "revision_deployed", "same_unit", "same_null_policy", "output_preserved"} <= {
        p["premise_id"] for p in held
    }
    open_ = [p for p in decision["premises"] if p["stage"] == "before_applying"]
    assert open_ and {p["result"] for p in open_} == {"unknown"}
    assert {p["needed"] for p in open_} <= set(seen.advice["prerequisites"])
    assert seen.advice["owner"] == "team-data-platform"


RESTRICTED = """  allowed_response_types: [escalation, collect_evidence]
  required_fields: [scope, target, validation, rollback]"""


def test_a_response_the_playbook_does_not_allow_is_withheld(lab: Lab, tmp_path: Path) -> None:
    folder = playbook_dir(tmp_path, "")
    (folder / "coordination_lease.yaml").unlink()
    path = folder / "schema_contract.yaml"
    text = path.read_text()
    start = text.index("  allowed_response_types:")
    end = text.index("  safety_conditions:")
    path.write_text(f"{text[:start]}{RESTRICTED}\n{text[end:]}")
    files = files_of("golden_documented", ROOT / "eval/cases")
    seen = lab.investigate(files, "golden_documented", playbooks_dir=folder)
    assert_withheld(seen)
    assert premises(seen)["response_allowed"] == "contradicted"
    assert seen.diagnosis["cause_grade"] == "High"


@pytest.mark.parametrize(
    ("declared", "written"),
    [
        (
            "allowed_response_types: [collect_evidence, escalation]",
            "allowed_response_types: [restart_cluster]",
        ),
        ("required_fields: []", "required_fields: [budget]"),
        ("safety_conditions: []", "safety_conditions: [ask_nicely]"),
    ],
)
def test_a_playbook_may_only_declare_rules_that_exist(tmp_path: Path, declared: str, written: str) -> None:
    from tests.test_temporary_playbook import LEASE

    with pytest.raises(PlaybookError, match="unknown"):
        PlaybookRegistry.load(playbook_dir(tmp_path, LEASE.replace(declared, written)))


async def test_a_change_that_cites_a_missing_record_cannot_be_published(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    content, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    for edit in (
        lambda c: c["recommendation"]["proposed_change"].update(evidence_ids=["E9999"]),
        lambda c: c["recommendation"]["proposed_change"].update(evidence_ids=[]),
        lambda c: c["recommendation"]["decision"]["premises"][0].update(evidence_ids=["E9999"]),
        lambda c: c["diagnosis"]["causal_links"][0].update(claim_id="C99"),
    ):
        changed = json.loads(json.dumps(content))
        edit(changed)
        with pytest.raises(PackageRejected):
            check_citations(ApprovalPackage.model_validate(changed))


async def test_advice_that_lost_a_word_to_the_privacy_screen_is_taken_back(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    content, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    package = ApprovalPackage.model_validate(content)
    assert readable_advice(package) is package
    content["recommendation"]["proposed_change"]["diff"] = WITHHELD
    held = readable_advice(ApprovalPackage.model_validate(content)).recommendation
    assert held.status is RecommendationStatus.withheld_pending_evidence
    assert held.proposed_change is None and held.before_after is None
    assert "Read the new field" not in held.description


async def test_a_refused_model_proposal_leaves_no_words_behind(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    secret, person = "AKIA" + "Q7ZP4M2XW9LT6RBD", "maria.lopez@example.org"
    planner = {
        "hypotheses": [
            {
                "description": f"use key {secret} and write to {person}",
                "failure_class": "infrastructure",
                "expected_observations": ["task_failed_for_batch"],
                "check": {"capability": "runs.list", "resource": "prod-cluster"},
            }
        ]
    }
    diagnostician = {
        "claims": [
            {
                "subject": f"token {secret}",
                "relation": f"mail {person}",
                "object": secret,
                "kind": "inferred",
                "supporting_ids": ["E1"],
                "quoted": [f"password={secret}"],
            }
        ],
        "open_questions": [f"Is {person} the owner?"],
        "proposed_grade": "High",
    }
    client = RoleScriptedClient({"planner": [planner], "diagnostician": [diagnostician]})
    content, run_id = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, client)
    from sqlalchemy import text

    with migrator_engine.connect() as connection:
        rows = connection.execute(
            text("select payload from run_events where run_id = :r"), {"r": content["identity"]["run_id"]}
        ).scalars()
        told = json.dumps([json.dumps(row) for row in rows]) + json.dumps(content)
    assert secret not in told and person not in told
    [refused] = next(r for r in content["ai_contribution"]["roles"] if r["role"] == "planner")["details"][
        "refused"
    ]
    assert refused == {"proposal": "model proposal 1", "reason": "resource outside the investigation"}
