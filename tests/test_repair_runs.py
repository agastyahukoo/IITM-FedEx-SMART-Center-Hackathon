import copy
from collections.abc import Callable
from itertools import permutations
from typing import Any

import networkx as nx
import pytest

from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for
from tracer.common.timeutil import parse_ts
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import Claim, ClaimKind
from tracer.gateway.watch import Snapshot, failed_runs
from tracer.worker.analysis.runs import attempts
from tracer.worker.book import EvidenceBook
from tracer.worker.validator import ValidationContext, typed_support

Rows = list[dict[str, Any]]
TASK_ALERT = "al-1002"


def failing(files: Files) -> dict[str, Any]:
    return next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")


def success_of(run: dict[str, Any], **changed: Any) -> dict[str, Any]:
    return {k: v for k, v in run.items() if k != "error"} | {"status": "success"} | changed


def with_runs(
    make: Callable[[dict[str, Any]], Rows], order: tuple[int, ...] | None = None
) -> Callable[[Files], None]:

    def change(files: Files) -> None:
        runs, run = files["pipeline_runs.json"]["runs"], failing(files)
        rows = make(copy.deepcopy(run))
        place = runs.index(run)
        runs[place : place + 1] = [rows[i] for i in order] if order else rows
        files["manifest.json"]["primary_alert"] = TASK_ALERT

    return change


def look(lab: Lab, change: Callable[[Files], None], name: str, mode: str = "late_source") -> Investigated:
    return lab.investigate(files_for(mode, name, change), name)


def gaps(seen: Investigated) -> str:
    return " ".join(seen.package["investigation"]["coverage_gaps"])


CONFLICTS: list[tuple[str, Callable[[dict[str, Any]], Rows], int]] = [
    ("one of each", lambda r: [r, success_of(r)], 2),
    ("failure twice", lambda r: [r, copy.deepcopy(r), success_of(r)], 3),
]
ORDERS = [(kind, make, order) for kind, make, n in CONFLICTS for order in permutations(range(n))]


@pytest.mark.parametrize(
    ("make", "order"),
    [(m, o) for _, m, o in ORDERS],
    ids=[f"{k}-{''.join(map(str, o))}" for k, _, o in ORDERS],
)
def test_a_conflict_is_inconclusive_in_every_order(lab: Lab, make: Any, order: tuple[int, ...]) -> None:
    seen = look(lab, with_runs(make, order), "contested-run")
    assert seen.verdict == "INCONCLUSIVE"
    assert seen.advice["status"] != "proposed_not_applied"
    assert seen.advice["proposed_change"] is None and seen.advice["before_after"] is None
    cited = [seen.record(i) for i in seen.package["observation"]["trigger_evidence_ids"] if i.startswith("E")]
    states = {r["values"]["status"] for r in cited if r["source_type"] == "task_run"}
    assert states == {"failed", "success"}
    assert "disagree" in seen.package["observation"]["verdict_reason"]
    assert "scheduler" in gaps(seen) and "sched-0900" in gaps(seen)
    for text in (seen.surfaces["report.md"], seen.surfaces["report.html"]):
        assert "disagree" in text
    assert not seen.claims("failed") and not seen.claims("caused")


def test_a_repeated_identical_failure_is_real(lab: Lab) -> None:
    seen = look(lab, with_runs(lambda r: [r, copy.deepcopy(r), copy.deepcopy(r)]), "repeated-failure")
    assert seen.verdict == "REAL"
    assert seen.package["observation"]["locations"]["first_failing_component"] == HARBOR.stage


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_a_later_successful_retry_is_a_recovery(lab: Lab, order: tuple[int, ...]) -> None:
    def retried(run: dict[str, Any]) -> Rows:
        later = {"attempt": 2, "started_at": "2026-12-14T09:03:00Z", "ended_at": "2026-12-14T09:03:40Z"}
        return [run, success_of(run, **later)]

    assert look(lab, with_runs(retried, order), "healed-run").verdict == "RECOVERED"


def test_a_success_without_any_failure_is_a_false_alarm(lab: Lab) -> None:
    seen = look(lab, with_runs(lambda r: [success_of(r)]), "quiet-run")
    assert seen.verdict == "FALSE_ALARM"


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize(
    ("first", "second", "verdict"),
    [
        ({"record_revision": 1}, {"record_revision": 2}, "FALSE_ALARM"),
        ({"record_revision": 2}, {"record_revision": 1}, "REAL"),
        ({"record_id": "a"}, {"record_id": "b", "supersedes": "a"}, "FALSE_ALARM"),
        ({"record_id": "a", "supersedes": "b"}, {"record_id": "b"}, "REAL"),
        ({"authoritative": True}, {"authoritative": False}, "REAL"),
        ({"record_revision": 2}, {"record_revision": 2}, "INCONCLUSIVE"),
        ({"authoritative": True}, {"authoritative": True}, "INCONCLUSIVE"),
        ({"record_revision": 1}, {}, "INCONCLUSIVE"),
    ],
)
def test_only_the_sources_own_revision_settles_a_conflict(
    lab: Lab, first: dict[str, Any], second: dict[str, Any], verdict: str, order: tuple[int, ...]
) -> None:
    change = with_runs(lambda r: [r | first, success_of(r, **second)], order)
    assert look(lab, change, "revised-run").verdict == verdict


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_another_tasks_own_failure_still_makes_the_pipeline_incident_real(
    lab: Lab, order: tuple[int, ...]
) -> None:
    contested = with_runs(lambda r: [r, success_of(r)], order)

    def change(files: Files) -> None:
        contested(files)
        runs = files["pipeline_runs.json"]["runs"]
        skipped = next(r for r in runs if r["status"] == "skipped")
        skipped |= {"status": "failed", "upstream_failed": [], "error": "disk quota exceeded on /scratch"}
        skipped |= {"started_at": "2026-12-14T09:02:00Z", "ended_at": "2026-12-14T09:03:00Z"}
        for alert in files["alerts.json"]["alerts"]:
            if alert["alert_id"] == TASK_ALERT:
                alert["resource"] = {"name": HARBOR.pipeline, "type": "pipeline"}
                alert["message"] = f"pipeline {HARBOR.pipeline} failed for batch 09:00"
        files["catalog.json"]["assets"].append(
            {"name": HARBOR.pipeline, "type": "pipeline", "criticality": "standard", "owner": "team-port"}
        )

    seen = look(lab, change, "two-tasks")
    assert seen.verdict == "REAL"
    assert seen.package["observation"]["locations"]["first_failing_component"] == HARBOR.publish
    assert "disagree" in gaps(seen)


def late_delivery(make: Callable[[dict[str, Any]], Rows], order: tuple[int, ...]) -> Callable[[Files], None]:
    contested = with_runs(make, order)

    def change(files: Files) -> None:
        contested(files)
        files["manifest.json"]["primary_alert"] = "al-1001"

    return change


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_a_late_delivery_stays_real_and_other_systems_can_place_the_failure(
    lab: Lab, order: tuple[int, ...]
) -> None:
    change = late_delivery(lambda r: [r, success_of(r)], order)
    seen = look(lab, change, "late-and-contested", "contract_drift")
    assert seen.verdict == "REAL"
    assert seen.package["observation"]["locations"]["first_failing_component"] == HARBOR.stage
    assert seen.diagnosis["failure_class"] == "schema_contract"
    assert seen.diagnosis["cause_grade"] == "Medium"
    failed = seen.claims("failed")[0]
    against = [seen.record(i)["values"]["status"] for i in failed["conflicting_ids"]]
    assert against == ["success"] and "disagree" in gaps(seen)


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_a_late_delivery_without_other_proof_names_no_failed_task(lab: Lab, order: tuple[int, ...]) -> None:
    contested = late_delivery(lambda r: [r, success_of(r)], order)

    def change(files: Files) -> None:
        contested(files)
        runs = files["pipeline_runs.json"]["runs"]
        files["pipeline_runs.json"]["runs"] = [r for r in runs if r["status"] != "skipped"]

    seen = look(lab, change, "late-unproven")
    assert seen.verdict == "REAL" and not seen.claims("failed")
    assert seen.advice["proposed_change"] is None and "disagree" in gaps(seen)


BATCH = "2026-12-14T09:00:00Z"


def record(number: int, status: str, **values: Any) -> Evidence:
    said = {
        "run_id": "r-1",
        "task": "shape",
        "batch": BATCH,
        "attempt": 1,
        "started_at": "2026-12-14T09:01:10Z",
    }
    said = {
        k: v for k, v in (said | {"ended_at": "2026-12-14T09:01:30Z", "status": status} | values).items() if v
    }
    start = said.get("started_at")
    return Evidence(
        evidence_id=f"E{number}",
        incident_id="i",
        capability="runs.list",
        source_type="task_run",
        locator={"file": "pipeline_runs.json", "index": number},
        origin_key=f"run:{number}",
        event_time=parse_ts(start) if start else None,
        retrieval_time=parse_ts(BATCH),
        values=said,
        sha256="0" * 64,
    )


LATER = {"started_at": "2026-12-14T09:05:00Z", "ended_at": "2026-12-14T09:06:00Z"}


@pytest.mark.parametrize(
    ("rows", "states"),
    [
        ([("failed", {}), ("success", {})], ["conflict"]),
        ([("failed", {}), ("failed", {}), ("success", {})], ["conflict"]),
        ([("failed", {"run_id": None}), ("success", {})], ["conflict"]),
        ([("failed", {"run_id": None}), ("success", {"run_id": None})], ["conflict"]),
        ([("failed", {}), ("skipped", {})], ["conflict"]),
        ([("running", {"ended_at": None}), ("failed", {})], ["failed"]),
        ([("failed", {}), ("", {})], ["failed"]),
        ([("failed", {}), ("failed", {})], ["failed"]),
        ([("failed", {}), ("success", {"attempt": 2, **LATER})], ["failed", "success"]),
        ([("failed", {}), ("success", LATER)], ["failed", "success"]),
        ([("failed", {}), ("success", {"run_id": "r-2", **LATER})], ["failed", "success"]),
        ([("failed", {}), ("success", {"run_id": "r-2"})], ["success", "failed"]),
        ([("success", {}), ("success", {"attempt": 2}), ("failed", {"attempt": 2})], ["success", "conflict"]),
    ],
)
def test_attempts_do_not_depend_on_the_order_of_the_records(
    rows: list[tuple[str, dict[str, Any]]], states: list[str]
) -> None:
    for order in permutations(range(len(rows))):
        records = [record(n, rows[i][0], **rows[i][1]) for n, i in enumerate(order, 1)]
        assert [a.state for a in attempts(records)] == states, order


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_the_monitor_raises_a_disputed_failure_in_either_order(order: tuple[int, ...]) -> None:
    row = {"run_id": "r-1", "task": "shape", "batch": BATCH, "attempt": 1, "started_at": BATCH}
    pair = [{**row, "status": "failed", "error": "no space"}, {**row, "status": "success"}]
    snap = Snapshot({"pipeline_runs.runs": [pair[i] for i in order]}, parse_ts(BATCH))
    assert [f.asset for f in failed_runs(snap)] == ["shape"]
    replaced = [{**pair[0], "record_revision": 1}, {**pair[1], "record_revision": 2}]
    assert not failed_runs(Snapshot({"pipeline_runs.runs": [replaced[i] for i in order]}, parse_ts(BATCH)))


@pytest.mark.parametrize("disputed", [True, False])
def test_a_claim_of_failure_needs_a_settled_record(disputed: bool) -> None:
    book = EvidenceBook()
    book.add(record(1, "failed"))
    if disputed:
        book.add(record(2, "success"))
    claim = Claim(
        claim_id="C1",
        subject="shape",
        relation="failed",
        object=f"failed for batch {BATCH}",
        kind=ClaimKind.observed,
        supporting_ids=["E1"],
        statement="shape failed",
    )
    said = typed_support(claim, ValidationContext(book, {}, [], nx.DiGraph(), None))
    assert said.startswith("fail" if disputed else "pass")
    assert ("E2" in said) is disputed
