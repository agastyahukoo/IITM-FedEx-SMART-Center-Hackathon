import asyncio
import itertools
import json
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.inprocess import Engines, Runner, settings_for
from eval.semantic import paired, semantic_issues
from tracer.exports.render import render_html

ROOT = Path(__file__).resolve().parent.parent
BUNDLES = ROOT / "eval/review4/bundles"
EXPECTED = json.loads((ROOT / "eval/review4/expected.json").read_text())["bundles"]
Edit = Callable[[Path], None]


def edit(path: Path, change: Callable[[Any], None]) -> None:
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def samples_at_ten(base: str, values: list[dict[str, Any]]) -> Edit:
    def apply(folder: Path) -> None:
        def change(data: dict[str, Any]) -> None:
            kept = [s for s in data["samples"] if s["sampled_at"] != "2026-12-18T10:00:00Z"]
            stamp = {"sampled_at": "2026-12-18T10:00:00Z", "batch": "2026-12-18T10:00:00Z"}
            data["samples"] = kept + [
                {"asset": "shipment_units", "metric": "row_count"} | stamp | v for v in values
            ]

        edit(folder / "metrics.json", change)

    return apply


def deployments(
    extra: list[dict[str, Any]], first: dict[str, Any] | None = None, before: bool = False
) -> Edit:
    def apply(folder: Path) -> None:
        def change(data: dict[str, Any]) -> None:
            if first:
                data["deployments"][0] |= first
            data["deployments"] = extra + data["deployments"] if before else data["deployments"] + extra

        edit(folder / "deployments.json", change)

    return apply


def regrant(at: str) -> dict[str, Any]:
    return {
        "deploy_id": "d-2",
        "target": "billing",
        "kind": "identity",
        "deployed_at": at,
        "identity": "billing-loader",
        "permission": "roles/bigquery.dataViewer",
        "resource": "example-project:billing.raw_invoices",
        "change": "added",
        "summary": "restore viewer",
    }


def another_namespace(folder: Path) -> None:
    def change(data: dict[str, Any]) -> None:
        data["jobs"][1]["referenced_tables"] = ["raw_invoices", "example-project:payroll.raw_invoices"]

    edit(folder / "warehouse_jobs.json", change)
    deployments([], {"resource": "raw_invoices"})(folder)


def window_sample(at: str) -> Edit:
    def apply(folder: Path) -> None:
        def change(data: dict[str, Any]) -> None:
            data["samples"].append(
                {"asset": "shipment_units", "metric": "row_count", "value": 100, "sampled_at": at}
            )

        edit(folder / "metrics.json", change)

    return apply


def price(folder: Path) -> None:
    def change(data: dict[str, Any]) -> None:
        data["samples"].append(
            {
                "asset": "shipment_units",
                "metric": "unit_price",
                "value": 95,
                "sampled_at": "2026-12-18T10:00:00Z",
                "batch": "2026-12-18T10:00:00Z",
            }
        )

    edit(folder / "metrics.json", change)


HIGH, LOW, DUP = {"value": 100}, {"value": 20}, {"value": 100}
ORDERS = {
    f"st_order_{i}": samples_at_ten("same_time_a", list(p))
    for i, p in enumerate(itertools.permutations([HIGH, LOW, DUP]))
}
VARIANTS: dict[str, tuple[str, Edit, dict[str, Any]]] = {
    **{name: ("same_time_a", change, {"verdict": "INCONCLUSIVE"}) for name, change in ORDERS.items()},
    "st_duplicate": ("same_time_a", samples_at_ten("", [HIGH, DUP]), {"verdict": "REAL"}),
    "st_revised_up": (
        "same_time_a",
        samples_at_ten("", [LOW | {"revision": 1}, HIGH | {"revision": 2}]),
        {"verdict": "REAL"},
    ),
    "st_revised_up_reversed": (
        "same_time_a",
        samples_at_ten("", [HIGH | {"revision": 2}, LOW | {"revision": 1}]),
        {"verdict": "REAL"},
    ),
    "st_revised_down": (
        "same_time_a",
        samples_at_ten("", [HIGH | {"revision": 1}, LOW | {"revision": 2}]),
        {"verdict": "FALSE_ALARM"},
    ),
    "st_final_over_preliminary": (
        "same_time_a",
        samples_at_ten("", [HIGH | {"status": "final"}, LOW | {"status": "preliminary"}]),
        {"verdict": "REAL"},
    ),
    "win_outside": ("window_empty", window_sample("2026-12-18T09:57:59Z"), {"verdict": "INCONCLUSIVE"}),
    "win_edge": ("window_empty", window_sample("2026-12-18T09:58:00Z"), {"verdict": "REAL"}),
    "metric_present": ("different_metric", price, {"verdict": "REAL"}),
    "pv_ambiguous": ("matching_role", another_namespace, {"restoration": "withheld"}),
    "pv_unique_short": (
        "matching_role",
        deployments([], {"resource": "raw_invoices"}),
        {"restoration": "proposed"},
    ),
    "pv_principal": (
        "matching_role",
        deployments([], {"identity": "billing-loader-old"}),
        {"restoration": "withheld"},
    ),
    "pv_regrant": (
        "matching_role",
        deployments([regrant("2026-12-18T05:50:00Z")]),
        {"restoration": "withheld"},
    ),
    "pv_regrant_first": (
        "matching_role",
        deployments([regrant("2026-12-18T05:50:00Z")], before=True),
        {"restoration": "withheld"},
    ),
    "pv_regrant_after": (
        "matching_role",
        # The binding is back since the failure, so restoring it again would correct nothing.
        deployments([regrant("2026-12-18T06:30:00Z")]),
        {"restoration": "withheld"},
    ),
    "pv_dataset_scope": (
        "matching_role",
        deployments([], {"resource": "example-project:billing", "scope": "dataset"}),
        {"restoration": "proposed"},
    ),
    "pv_other_dataset_scope": (
        "matching_role",
        deployments([], {"resource": "example-project:payroll", "scope": "dataset"}),
        {"restoration": "withheld"},
    ),
}


@pytest.fixture(scope="module")
def runs(
    migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, tmp_path_factory: pytest.TempPathFactory
) -> dict[tuple[str, int], dict[str, Any]]:
    root = tmp_path_factory.mktemp("review4")
    bundles = root / "bundles"
    shutil.copytree(BUNDLES, bundles)
    for name, (base, change, _) in VARIANTS.items():
        shutil.copytree(BUNDLES / base, bundles / name)
        change(bundles / name)
    engines = Engines(migrator_engine, gateway_db, worker_db)
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for milestone in (1, 2):
        runner = Runner(engines, settings_for(bundles, root / f"runs{milestone}", milestone=milestone))
        labels = [*EXPECTED, *VARIANTS] if milestone == 2 else list(EXPECTED)
        for label in labels:
            out[(label, milestone)] = asyncio.run(runner.run(label)).package
    return out


def initiated(package: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in package["diagnosis"]["claims"] if c["relation"] == "initiated"]


def check(package: dict[str, Any], expected: dict[str, Any], milestone: int) -> None:
    observation, diagnosis, advice = package["observation"], package["diagnosis"], package["recommendation"]
    if "verdict" in expected:
        assert observation["verdict"] == expected["verdict"]
    if reason := expected.get("reason"):
        assert reason in package["observation"]["verdict_reason"]
    if "initiating_change" in expected:
        assert bool(initiated(package)) == expected["initiating_change"]
    if expected.get("no_denial_claim"):
        assert "denied" not in diagnosis["root_cause_statement"].lower()
    restoration = expected.get("restoration")
    if milestone == 1:
        assert advice["status"] != "proposed_not_applied"
    elif restoration == "proposed":
        assert advice["status"] == "proposed_not_applied"
        assert advice["description"].startswith("Restore the binding")
        assert re.search(r"not on its (?:dataset or )?project", advice["description"])
    elif restoration == "withheld":
        assert advice["status"] == "withheld_pending_evidence"
        assert "Restore" not in advice["description"]
        assert advice["withheld_reason"]
    assert package["review"]["decision_state"] == "awaiting_review"


@pytest.mark.parametrize("milestone", [1, 2])
@pytest.mark.parametrize("label", sorted(EXPECTED))
def test_review_case_meets_its_expectation(
    runs: dict[tuple[str, int], dict[str, Any]], label: str, milestone: int
) -> None:
    check(runs[(label, milestone)], EXPECTED[label], milestone)


@pytest.mark.parametrize("label", sorted(VARIANTS))
def test_variant_meets_its_expectation(runs: dict[tuple[str, int], dict[str, Any]], label: str) -> None:
    check(runs[(label, 2)], VARIANTS[label][2], 2)


def test_reordered_samples_give_one_verdict_and_cite_both_readings(
    runs: dict[tuple[str, int], dict[str, Any]],
) -> None:
    labels = ["same_time_a", "same_time_b", *ORDERS]
    verdicts = {runs[(label, 2)]["observation"]["verdict"] for label in labels}
    assert verdicts == {"INCONCLUSIVE"}
    for label in labels:
        reason = runs[(label, 2)]["observation"]["verdict_reason"]
        assert "20 (" in reason and "100 (" in reason


def test_the_unrelated_change_is_excluded_by_name(runs: dict[tuple[str, int], dict[str, Any]]) -> None:
    for label, gap in (
        ("other_dataset", "dataset payroll is not billing"),
        ("other_project", "project other-project is not example-project"),
    ):
        assert gap in runs[(label, 2)]["diagnosis"]["root_cause_statement"]
    assert (
        "permission list of roles/bigquery.unverifiedCustomRole"
        in runs[("unknown_role", 2)]["recommendation"]["withheld_reason"]
    )
    assert "removed or only edited" in runs[("unknown_action", 2)]["recommendation"]["withheld_reason"]


def test_the_synthetic_markers_never_reach_an_output(runs: dict[tuple[str, int], dict[str, Any]]) -> None:
    markers = EXPECTED["isolated_text"]["privacy_markers"]
    for milestone in (1, 2):
        package = runs[("isolated_text", milestone)]
        for body in (json.dumps(package), render_html(package)):
            assert not [m for m in markers if m in body]
        flags = [
            f for r in package["evidence"]["records"] for f in r["flags"] if f["kind"] == "possible_injection"
        ]
        assert flags and all(f["placeholder"] in json.dumps(package["evidence"]["records"]) for f in flags)


def mutated(
    package: dict[str, Any], source_type: str, change: Callable[[dict[str, Any]], None], pick: int = 0
) -> dict[str, Any]:
    copy = json.loads(json.dumps(package))
    records = [r for r in copy["evidence"]["records"] if r["source_type"] == source_type]
    change(records[pick]["values"])
    return copy


MUTATIONS: dict[str, tuple[str, str, Callable[[dict[str, Any]], None], str, int]] = {
    "other_dataset": (
        "matching_role",
        "deployment_event",
        lambda v: v.update(resource="example-project:payroll.raw_invoices"),
        "resource_mismatch",
        0,
    ),
    "other_project": (
        "matching_role",
        "deployment_event",
        lambda v: v.update(resource="other-project:billing.raw_invoices"),
        "resource_mismatch",
        0,
    ),
    "unknown_role": (
        "matching_role",
        "deployment_event",
        lambda v: v.update(permission="roles/bigquery.unverifiedCustomRole"),
        "role_mapping_unverified",
        0,
    ),
    "unknown_action": (
        "matching_role",
        "deployment_event",
        lambda v: v.update(change="edited"),
        "not_a_removal",
        0,
    ),
    "other_principal": (
        "matching_role",
        "deployment_event",
        lambda v: v.update(identity="billing-loader-old"),
        "principal_unconfirmed",
        0,
    ),
    "window_empty": (
        "window_present",
        "metric_sample",
        lambda v: v.update(sampled_at="2026-12-18T09:00:00Z", batch="2026-12-18T09:00:00Z"),
        "outside_window",
        -1,
    ),
    "different_metric": (
        "window_present",
        "alert",
        lambda v: v.update(metric="unit_price"),
        "named_metric_missing",
        0,
    ),
    "same_time": ("st_duplicate", "metric_sample", lambda v: v.update(value=20), "conflicting_readings", -1),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_the_semantic_check_rejects_each_injected_defect(
    runs: dict[tuple[str, int], dict[str, Any]], name: str
) -> None:
    base, kind, change, code, pick = MUTATIONS[name]
    original = runs[(base, 2)]
    assert semantic_issues(original) == []
    if not code:
        return
    assert code in {c for c, _ in semantic_issues(mutated(original, kind, change, pick))}


def test_every_review_package_and_variant_passes_the_semantic_check(
    runs: dict[tuple[str, int], dict[str, Any]],
) -> None:
    failures = {
        f"{label}@{m}": issues for (label, m), package in runs.items() if (issues := semantic_issues(package))
    }
    assert not failures


def test_reordered_review_inputs_agree(runs: dict[tuple[str, int], dict[str, Any]]) -> None:
    assert paired(runs[("same_time_a", 2)], runs[("same_time_b", 2)]) == []
    for name in ORDERS:
        assert paired(runs[("same_time_a", 2)], runs[(name, 2)]) == []


def test_a_denial_from_an_unlinked_job_is_rejected(runs: dict[tuple[str, int], dict[str, Any]]) -> None:
    package = json.loads(json.dumps(runs[("unlinked_job", 2)]))
    assert semantic_issues(package) == []
    denied = "The failing operation was denied by authorisation."
    package["diagnosis"]["root_cause_statement"] = denied

    assert {c for c, _ in semantic_issues(package)} == {"denial_without_record", "narrative_polarity"}
    package["diagnosis"]["narrative"][-1]["text"] = f"{denied} The cause is graded Low."
    assert {c for c, _ in semantic_issues(package)} == {"denial_without_record"}
    unlinked = json.loads(json.dumps(package["evidence"]["records"][-1]))
    unlinked |= {"evidence_id": "E90", "source_type": "warehouse_job"}
    unlinked["values"] = {
        "job_id": "job-different",
        "state": "FAILED",
        "error": {
            "reason": "accessDenied",
            "message": "Access Denied: Table example-project:billing.raw_invoices",
        },
    }
    package["evidence"]["records"].append(unlinked)
    assert {c for c, _ in semantic_issues(package)} == {"denial_from_unlinked_record"}
