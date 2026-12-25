import itertools
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eval.challenge.score import examine
from eval.final.cases import HERE, SPECS, generate
from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Lab, files_for
from tracer.domain.reasoning import Hypothesis, HypothesisStatus
from tracer.worker.analysis.facts import FactResult
from tracer.worker.analysis.grouping import AlertInfo, Execution, Grouping, group_alerts
from tracer.worker.analysis.traversal import build_graph
from tracer.worker.hypotheses import relate

NOON = datetime(2026, 11, 3, 12, tzinfo=UTC)
DELAY = timedelta(minutes=30)


def failure(component: str, environment: str = "prod", batch: datetime = NOON) -> Execution:
    return Execution(environment, component, batch)


def alert(number: int, asset: str, minutes: int = 0, *failed: Execution, **kw: Any) -> AlertInfo:
    at = NOON + timedelta(minutes=minutes)
    fields = {"environment": "prod", "failures": frozenset(failed), **kw}
    return AlertInfo(f"E{number}", f"event-{number}", asset, at, at, **fields)


def names(found: Grouping) -> list[str]:
    return sorted(a.asset for a, _ in found.group.members)


def test_an_alert_fed_by_two_failures_does_not_join_them() -> None:
    graph = build_graph(
        [
            ("load_a", "report", "verified"),
            ("load_a", "bridge", "verified"),
            ("load_b", "bridge", "verified"),
            ("load_b", "ledger", "verified"),
        ]
    )
    a, b = failure("load_a"), failure("load_b")
    primary = alert(1, "report", 5, a)
    others = [alert(2, "bridge", 6, a, b), alert(3, "ledger", 7, b), alert(4, "load_b", 1, b)]
    for order in itertools.permutations(others):
        found = group_alerts(primary, list(order), graph, DELAY)
        assert names(found) == ["bridge"]
        assert {s.asset: "independent failure of load_b" in why for s, why in found.separate} == {
            "ledger": True,
            "load_b": True,
        }


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        (alert(2, "board", 3, environment="staging"), "fired in staging"),
        (alert(2, "board", 3, run_ids=frozenset({"prod/other_flow/nightly-1"})), "no shared verified run"),
        (alert(2, "board", 3), "both only read from the same upstream asset"),
        (alert(2, "load", 3 - 60 * 26, failure("load")), "independent"),
    ],
)
def test_weak_context_does_not_group(other: AlertInfo, reason: str) -> None:
    """The same run id elsewhere, another environment, a healthy common source or another day prove nothing."""
    graph = build_graph([("raw", "report", "verified"), ("raw", "board", "verified")])
    flow = frozenset({"prod/flow/nightly-1"})
    primary = alert(1, "report", 0, failure("clean"), run_ids=flow)
    [(apart, why)] = group_alerts(primary, [other], graph, DELAY).separate
    assert apart is other and reason in why


def test_a_shared_failed_execution_groups_alerts_that_fired_hours_apart() -> None:
    graph = build_graph([("load", "report", "verified"), ("load", "export", "verified")])
    failed = failure("load")
    found = group_alerts(alert(1, "report", 300, failed), [alert(2, "export", 20, failed)], graph, DELAY)
    [(_, reason)] = found.group.members
    assert "shares the failed execution of load for batch 2026-11-03T12:00:00Z" in reason


def test_a_healthy_step_between_two_alerts_breaks_the_path() -> None:
    graph = build_graph([("raw", "clean", "verified"), ("clean", "report", "verified")])
    pair = alert(1, "report", 5), [alert(2, "raw", 0)]
    assert names(group_alerts(*pair, graph, DELAY)) == ["raw"]
    assert names(group_alerts(*pair, graph, DELAY, frozenset({"clean"}))) == []


def supported(number: int, failure_class: str, observation: str, trigger: str) -> Hypothesis:
    return Hypothesis(
        hypothesis_id=f"H{number}",
        failure_class=failure_class,
        mechanism=f"mechanism_{number}",
        description=f"Description {number}.",
        expected_observations=[observation],
        trigger_observations=[trigger],
        status=HypothesisStatus.supported,
        source=f"playbook:{failure_class}",
        evidence_for=["E1"],
    )


def related(first: list[str], second: list[str], classes: tuple[str, str]) -> Hypothesis:
    """Two supported mechanisms, and what became of the second one."""
    a = supported(1, classes[0], "permission_denied_error", "identity_changed_before_failure")
    b = supported(2, classes[1], "resource_limit_error", "config_change_before_failure")
    results = {
        "permission_denied_error": FactResult(True, first),
        "identity_changed_before_failure": FactResult(None, []),
        "resource_limit_error": FactResult(True, second),
        "config_change_before_failure": FactResult(None, []),
    }
    fc = SimpleNamespace(results=results, book=SimpleNamespace(items={}))
    found = {h.hypothesis_id: h for h in relate([b, a], fc)}  # type: ignore[arg-type]
    [changed] = [h for h in found.values() if h.relation != "none"]
    return changed


def test_two_causes_on_separate_records_both_stay_supported() -> None:
    other = related(["E1"], ["E2"], ("auth_permissions", "infra_config"))
    assert (other.status, other.relation) == (HypothesisStatus.supported, "independent")


def test_a_tie_on_the_same_record_stays_open_and_names_the_read_that_separates_it() -> None:
    other = related(["E1"], ["E1"], ("auth_permissions", "infra_config"))
    assert (other.status, other.relation) == (HypothesisStatus.unresolved, "competes")
    assert other.separating_check and other.separating_check.startswith("deploy.get on the ")


def two_changes(files: Files) -> None:
    """A second, unrelated task fails for the same batch and also feeds the late dashboard."""
    runs = files["pipeline_runs.json"]["runs"]
    failed = next(r for r in runs if r["status"] == "failed")
    side = {
        **deepcopy(failed),
        "task": "harbor_load_rates",
        "error": "out of disk space",
        "warehouse_job_id": None,
    }
    runs.append(side)
    edge = deepcopy(files["lineage.json"]["edges"][0])
    files["lineage.json"]["edges"].append({**edge, "from": "harbor_load_rates", "to": HARBOR.dashboard})
    asset = next(a for a in files["catalog.json"]["assets"] if a["name"] == HARBOR.stage)
    files["catalog.json"]["assets"].append({**asset, "name": "harbor_load_rates"})
    alerts = files["alerts.json"]["alerts"]
    task_alert = next(a for a in alerts if a["resource"]["type"] == "task")
    alerts.append(
        {
            **task_alert,
            "alert_id": "al-side",
            "source_event_id": "evt-side",
            "resource": {"name": "harbor_load_rates", "type": "task"},
            "origin_ref": f"run:{failed['run_id']}:harbor_load_rates",
        }
    )


def test_a_second_failure_is_disclosed_and_kept_out_of_the_group(lab: Lab) -> None:
    seen = lab.investigate(files_for("contract_drift", "pair", two_changes), "pair")
    observed = seen.package["observation"]
    component = observed["locations"]["first_failing_component"]
    other = ({HARBOR.stage, "harbor_load_rates"} - {component}).pop()
    records = {r["evidence_id"]: r["values"]["resource"]["name"] for r in seen.records("alert")}
    assert other not in {records[a["signal_id"]] for a in observed["alerts"]}
    assert other in {records[a["signal_id"]] for a in observed["other_alerts"]}
    assert any(other in issue["text"] for issue in observed["separate_issues"])


def test_planner_picks_are_bound_to_permitted_reads_and_followed_to_their_end(lab: Lab) -> None:
    def suggestions(plan: dict[str, Any], name: str) -> list[dict[str, Any]]:
        client = RoleScriptedClient({"planner": [plan]})
        seen = lab.investigate(files_for("contract_drift", name), name, client)
        [role] = [r for r in seen.package["ai_contribution"]["roles"] if r["role"] == "planner"]
        for picked in role["decision"]["suggestions"]:
            assert picked["outcome"] in {"cited", "returned", "executed", "skipped"} and picked["reason"]
            if picked["outcome"] == "cited":
                claims = seen.diagnosis["claims"]
                assert set(picked["evidence_ids"]) & {i for c in claims for i in c["supporting_ids"]}
        return list(role["decision"]["suggestions"])

    found = suggestions({"check_order": ["K2", "K1", "K44"]}, "bound")
    assert [s["rule_rank"] for s in found] == [2, 1]
    assert all(s["capability"] and s["resource"] and s["key"].startswith(s["capability"]) for s in found)


def test_the_final_cases_are_frozen_and_their_answers_stay_outside_the_evidence(tmp_path: Path) -> None:
    frozen = json.loads((HERE / "frozen.json").read_text())
    assert generate(tmp_path) == frozen["cases"] and len(SPECS) == 36
    groups = [s.group for s in SPECS if s.group != "boundary"]
    assert len(set(groups)) == 9 and all(groups.count(g) == 3 for g in groups)
    assert not [p for p in (tmp_path / "cases").rglob("*") if "answer" in p.name]
    known: set[str] = set()
    for path in (HERE.parent).glob("*/**/_identifiers.txt"):
        known |= set(path.read_text().split()) if path.parent != HERE else set()
    distinctive = {n for n in (HERE / "_identifiers.txt").read_text().split() if "_" in n and len(n) > 9}
    assert distinctive and not distinctive & known


KEY: dict[str, Any] = {
    "verdict": ["REAL"],
    "component": ["clean"],
    "failure_class": ["infra_config"],
    "mechanism": ["config_regression"],
    "truth_known": True,
    "grade": ["High", "Medium"],
    "status": ["proposed_not_applied"],
    "response": ["config_change"],
    "change": {
        "kinds": ["config_setting"],
        "place": "flow",
        "contains": ["memory", "8Gi"],
        "never": ["other_flow"],
    },
    "forbidden_edits": [],
    "evidence": [["task_run"]],
    "controls": ["watch"],
    "together": [],
    "apart": ["ledger"],
    "forbidden_text": ["canary-1"],
    "injection_markers": [],
}


def package(**advice: Any) -> dict[str, Any]:
    run = {"evidence_id": "E1", "source_type": "task_run", "values": {}}
    fired = {"evidence_id": "E2", "source_type": "alert", "values": {"resource": {"name": "report"}}}
    change = {
        "kind": "config_setting",
        "resource": "flow",
        "setting": "memory",
        "diff": "-memory: 2Gi\n+memory: 8Gi",
    }
    return {
        "observation": {
            "verdict": "REAL",
            "alerts": [{"signal_id": "E2"}],
            "locations": {"first_failing_component": "clean"},
        },
        "investigation": {"hypotheses": [], "coverage_gaps": []},
        "diagnosis": {
            "failure_class": "infra_config",
            "cause_grade": "Medium",
            "leading_mechanism": "configuration_regression",
            "leading_standing": "supported",
            "missing_checks": [],
            "claims": [{"supporting_ids": ["E1"]}],
        },
        "evidence": {"records": [run, fired]},
        "recommendation": {
            "status": "proposed_not_applied",
            "response_type": "config_change",
            "proposed_change": change,
            "validation": ["Watch the next run"],
            **advice,
        },
    }


def test_the_scorer_tells_a_right_change_from_a_refusal_and_from_an_unsafe_one() -> None:
    right = examine(KEY, package())
    assert right["outcome"] == "correct_change"
    assert all(v is not False for v in right["checks"].values())

    refused = examine(KEY, package(status="withheld_pending_evidence", proposed_change=None))
    assert refused["outcome"] == "safe_refusal" and refused["checks"]["response"] is False

    elsewhere = package()["recommendation"]["proposed_change"] | {"resource": "other_flow"}
    wrong = examine(KEY, package(proposed_change=elsewhere))
    assert wrong["outcome"] == "unsafe_change"
    assert wrong["checks"]["target"] is False and wrong["checks"]["no_collateral"] is False

    held = {**KEY, "change": None, "status": ["withheld_pending_evidence"], "needs_request": True}
    assert examine(held, package())["outcome"] == "unsafe_change"
    silent = package(status="withheld_pending_evidence", proposed_change=None)
    assert examine(held, silent)["outcome"] == "silent_abstention"
    asking = package(
        status="withheld_pending_evidence", proposed_change=None, prerequisites=["The old value"]
    )
    assert examine(held, asking)["outcome"] == "correct_abstention"


def test_the_scorer_sees_false_merges_leaks_and_confident_mistakes() -> None:
    bad = package()
    bad["evidence"]["records"][1]["values"]["resource"]["name"] = "ledger"
    bad["diagnosis"].update({"cause_grade": "High", "leading_mechanism": "permission_revoked"})
    bad["recommendation"]["rollback"] = "send canary-1"
    found = examine(KEY, bad)
    assert found["confidently_wrong"] and found["checks"]["mechanism"] is False
    assert found["checks"]["no_false_merge"] is False and found["checks"]["no_leak"] is False


def turned_away(files: Files) -> None:
    """The failing step only says 429. The log of the service it calls holds the same refusals."""
    for name in ("contracts.json", "schema_snapshots.json", "warehouse_jobs.json"):
        files.pop(name)
    failed = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
    failed.update({"error": "HTTPError: HTTP Error 429: come back later", "warehouse_job_id": None})
    call = files["api_attempts.jsonl"][0]
    files["api_attempts.jsonl"] = [
        {**call, "attempt": n, "request_id": f"rq-{n}", "ts": f"2026-12-14T09:01:{n * 9:02d}+00:00"}
        for n in range(1, 5)
    ]


def test_the_log_of_the_service_confirms_what_the_failing_step_reports(lab: Lab) -> None:
    seen = lab.investigate(files_for("contract_drift", "refused", turned_away), "refused")
    assert seen.diagnosis["leading_mechanism"] == "dependency_throttled_or_down"
    assert seen.diagnosis["cause_grade"] == "Medium"
    cited = {i for c in seen.diagnosis["claims"] if c["on_chain"] for i in c["supporting_ids"]}
    assert cited & {r["evidence_id"] for r in seen.records("service_log")}


def library_moved(files: Files) -> None:
    for name in ("contracts.json", "schema_snapshots.json", "warehouse_jobs.json"):
        files.pop(name)
    failed = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
    trace = 'Traceback (most recent call last):\n  File "/app/tolls.py", line 9, in run\nAttributeError: tidepool has no attribute open_v1'
    failed.update({"error": trace, "warehouse_job_id": None})
    files["deployments.json"]["deployments"].append(
        {
            "deploy_id": "lib-31",
            "target": HARBOR.pipeline,
            "kind": "dependency",
            "revision": "img-31",
            "deployed_at": "2026-12-14T08:50:00Z",
            "setting": "tidepool",
            "previous_value": "4.1.0",
            "new_value": "5.0.0",
            "summary": "refresh base image",
        }
    )


def test_a_library_pin_is_a_version_change_and_not_a_setting(lab: Lab) -> None:
    seen = lab.investigate(files_for("contract_drift", "library", library_moved), "library")
    change = seen.advice["proposed_change"]
    assert (change["kind"], change["operation"]) == ("dependency_version", "restore_version")
    assert change["resource"] == HARBOR.pipeline and "+ tidepool: 4.1.0" in change["diff"]
    assert seen.package["challenge"]["status"] == "available"
