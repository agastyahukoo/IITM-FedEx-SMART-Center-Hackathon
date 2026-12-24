import asyncio
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/repair/bundles"
CASES = [
    "access_control",
    "job_only",
    "missing_deploy",
    "unrelated_grant",
    "unknown_failure",
    "earlier_impact",
]


def edit(
    folder: Path, name: str, key: str, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
) -> None:
    path = folder / name
    data = json.loads(path.read_text())
    data[key] = change(data[key])
    path.write_text(json.dumps(data))


def run_as(identity: str) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    def change(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**r, "identity": identity} for r in runs]

    return change


def make_variants(root: Path) -> list[str]:
    plans: dict[str, tuple[str, Callable[[Path], None]]] = {
        "access_runs_as_loader": (
            "access_control",
            lambda f: edit(f, "pipeline_runs.json", "runs", run_as("billing-loader")),
        ),
        "access_runs_as_other": (
            "access_control",
            lambda f: edit(f, "pipeline_runs.json", "runs", run_as("reporting-reader")),
        ),
        "job_only_without_job": ("job_only", lambda f: (f / "warehouse_jobs.json").unlink()),
        "earlier_impact_without_producer_change": (
            "earlier_impact",
            lambda f: edit(
                f,
                "deployments.json",
                "deployments",
                lambda d: [x for x in d if x.get("deploy_id") != "dep-4411"],
            ),
        ),
    }
    for name, (base, change) in plans.items():
        shutil.copytree(BUNDLES / base, root / name)
        manifest = json.loads((root / name / "manifest.json").read_text())
        manifest["scenario_id"] = name
        (root / name / "manifest.json").write_text(json.dumps(manifest))
        change(root / name)
    return list(plans)


@pytest.fixture(scope="module")
def packages(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("grounded")
    for case in CASES:
        shutil.copytree(BUNDLES / case, root / "bundles" / case)
    labels = [*CASES, *make_variants(root / "bundles")]
    runner = Runner(
        Engines(migrator_engine, gateway_db, worker_db), settings_for(root / "bundles", root / "runs")
    )
    return {label: asyncio.run(runner.run(label)).package for label in labels}


def claims(package: dict[str, Any], relation: str) -> list[dict[str, Any]]:
    return [c for c in package["diagnosis"]["claims"] if c["relation"] == relation]


def record(package: dict[str, Any], evidence_id: str) -> dict[str, Any] | None:
    return next((r for r in package["evidence"]["records"] if r["evidence_id"] == evidence_id), None)


def text(package: dict[str, Any]) -> str:
    return json.dumps(package)


def test_the_denial_claim_cites_the_warehouse_job_that_holds_the_error(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["job_only"]
    (denial,) = claims(package, "caused")
    sources = {i: r["source_type"] for i in denial["supporting_ids"] if (r := record(package, i))}
    job = [i for i, kind in sources.items() if kind == "warehouse_job"]
    assert job, sources
    assert "accessDenied" in json.dumps(record(package, job[0]))
    assert "task_run" in sources.values()


def test_without_the_job_the_denial_is_not_claimed_but_the_failure_remains(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["job_only_without_job"]
    assert package["observation"]["verdict"] == "REAL"
    assert package["observation"]["locations"]["first_failing_component"] == "load_invoices"
    assert claims(package, "failed")
    assert not claims(package, "caused")
    assert package["diagnosis"]["cause_grade"] == "Low"
    assert "denied by authorisation" not in package["diagnosis"]["root_cause_statement"]


def test_a_denial_without_change_records_asserts_no_change_and_asks_for_the_audit_log(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["missing_deploy"]
    diagnosis, advice = package["diagnosis"], package["recommendation"]
    assert claims(package, "caused")
    assert not claims(package, "initiated")
    assert diagnosis["initiating_event"] is None
    assert "not established" in diagnosis["root_cause_statement"].lower()
    assert "preceded it" not in diagnosis["root_cause_statement"]
    assert advice["status"] == "withheld_pending_evidence"
    assert "audit log" in advice["description"]
    assert "Restore" not in advice["description"]


def test_an_unrelated_grant_is_excluded_and_never_restored(packages: dict[str, dict[str, Any]]) -> None:
    package = packages["unrelated_grant"]
    diagnosis, advice = package["diagnosis"], package["recommendation"]
    assert not claims(package, "initiated")
    assert diagnosis["initiating_event"] is None
    assert package["observation"]["locations"]["suspected_initiating_change"] is None
    assert "marketing_archive" in diagnosis["root_cause_statement"]
    assert advice["status"] != "proposed_not_applied"
    assert "Restore" not in advice["description"]
    assert advice["response_type"] != "permission_review"


def test_a_matching_removal_is_named_but_restoration_waits_for_the_runtime_identity(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["access_control"]
    assert not claims(package, "initiated")
    advice = package["recommendation"]
    assert "removed roles/bigquery.dataViewer on raw_invoices for billing-loader" in advice["description"]
    assert "not confirmed as the cause" in advice["description"]
    assert advice["status"] == "withheld_pending_evidence"
    assert "principal load_invoices ran as" in advice["withheld_reason"]


def test_a_confirmed_runtime_identity_allows_the_narrow_restoration(
    packages: dict[str, dict[str, Any]],
) -> None:
    advice = packages["access_runs_as_loader"]["recommendation"]
    assert advice["status"] == "proposed_not_applied"
    assert advice["description"].startswith("Restore the binding roles/bigquery.dataViewer on raw_invoices")
    assert "billing-loader" in advice["description"]


def test_a_removal_for_another_identity_does_not_explain_the_denial(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["access_runs_as_other"]
    assert not claims(package, "initiated")
    assert "Restore" not in package["recommendation"]["description"]
    assert "reporting-reader" in package["diagnosis"]["root_cause_statement"]


def test_an_unknown_failure_makes_no_change_claim_and_names_the_next_read(
    packages: dict[str, dict[str, Any]],
) -> None:
    package = packages["unknown_failure"]
    diagnosis = package["diagnosis"]
    assert diagnosis["cause_grade"] == "Low"
    assert diagnosis["root_cause"] is None
    assert not claims(package, "initiated") and not claims(package, "caused")
    assert package["recommendation"]["response_type"] not in {
        "code_change",
        "config_change",
        "permission_review",
    }
    assert diagnosis["missing_checks"]
    assert not any("an additional artifact" in m for m in diagnosis["missing_checks"])
    statements = [c["statement"] for c in diagnosis["claims"]]
    assert len(statements) == len(set(statements))


def test_a_corroborated_schema_change_stays_specific(packages: dict[str, dict[str, Any]]) -> None:
    diagnosis = packages["earlier_impact"]["diagnosis"]
    assert diagnosis["cause_grade"] == "High"
    assert "v2.14.0" in diagnosis["root_cause_statement"]
    assert "removed" in diagnosis["root_cause_statement"]


def test_removing_the_decisive_change_downgrades_and_keeps_the_symptom(
    packages: dict[str, dict[str, Any]],
) -> None:
    before, after = packages["earlier_impact"], packages["earlier_impact_without_producer_change"]
    assert not claims(after, "initiated")
    assert after["diagnosis"]["cause_grade"] != "High"
    assert "v2.14.0" not in after["diagnosis"]["root_cause_statement"]
    assert claims(after, "failed")[0]["statement"] == claims(before, "failed")[0]["statement"]
    assert after["observation"]["verdict"] == before["observation"]["verdict"]


@pytest.mark.parametrize("label", [*CASES, "access_runs_as_loader", "job_only_without_job"])
def test_root_statements_come_only_from_established_claims(
    packages: dict[str, dict[str, Any]], label: str
) -> None:
    package = packages[label]
    diagnosis = package["diagnosis"]
    assert "revision None" not in text(package)
    by_id = {c["claim_id"]: c for c in diagnosis["claims"]}
    if diagnosis["root_cause"]:
        root = by_id[diagnosis["root_cause"]]
        assert root["status"] == "established"
        assert diagnosis["root_cause_statement"].startswith(root["subject"])
    initiating = [c for c in diagnosis["claims"] if c["relation"] == "initiated"]
    assert diagnosis["initiating_event"] == (initiating[0]["statement"] if initiating else None)
    for claim in diagnosis["claims"]:
        assert claim["validator_results"]["grounding"] != "n/a" or claim["relation"] in {
            "affected",
            "at_risk",
            "observed",
        }
