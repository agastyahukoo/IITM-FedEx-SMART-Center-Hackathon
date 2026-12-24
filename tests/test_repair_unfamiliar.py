import json
from collections.abc import Callable
from typing import Any

import pytest

from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for
from tracer.worker.analysis.errors import read_error

TASK, PRODUCER = HARBOR.stage, HARBOR.producer
CHECKPOINT = "checkpoint epoch rejected: watermark moved backwards across an idle shard"
LEASE = "lease fencing token 41 superseded by 43 while sealing the segment"
QUORUM = "manifest witnesses disagree on the tail of ledger 7"
GONE = (
    "schema_snapshots.json",
    "warehouse_jobs.json",
    "contracts.json",
    "deployments.json",
    "api_attempts.jsonl",
)
SPECIFIC = {
    "schema_contract",
    "sql_transformation",
    "api_dependency",
    "auth_permissions",
    "infra_config",
    "framework_defect",
    "data_quality",
    "data_pipeline",
    "cloud_provider",
}


def unfamiliar(
    error: str, gone: tuple[str, ...] = GONE, more: Callable[[Files], None] | None = None
) -> Callable[[Files], None]:
    def change(files: Files) -> None:
        for name in gone:
            files.pop(name, None)
        for run in files["pipeline_runs.json"]["runs"]:
            if run.get("status") == "failed":
                run["error"] = error
        for job in files.get("warehouse_jobs.json", {}).get("jobs", []):
            if job.get("error"):
                job["error"] = error
        if more:
            more(files)

    return change


def look(lab: Lab, name: str, change: Callable[[Files], None], model: Any = None) -> Investigated:
    return lab.investigate(files_for("contract_drift", name, change), name, model)


def unexplained(seen: Investigated, error: str, component: str = TASK) -> None:
    found, advice = seen.diagnosis, seen.advice
    assert seen.verdict == "REAL" and found["cause_grade"] == "Low"
    assert (found["failure_class"], found["leading_mechanism"], found["root_cause"]) == ("other", None, None)
    assert seen.package["observation"]["failure_class_final"] == "other"
    assert seen.package["observation"]["locations"]["first_failing_component"] == component

    [failed] = seen.claims("failed")
    assert failed["status"] == "established" and failed["subject"] == component
    assert (
        "No cause is established" in found["root_cause_statement"] and error in found["root_cause_statement"]
    )
    assert not seen.claims("caused") and not seen.claims("initiated")

    assert advice["status"] == "withheld_pending_evidence" and advice["proposed_change"] is None
    assert advice["before_after"] is None and advice["response_type"] in {"collect_evidence", "escalation"}
    assert not any(mark in advice["description"] for mark in SPECIFIC)


@pytest.mark.parametrize("error", [CHECKPOINT, LEASE, QUORUM])
def test_an_unfamiliar_failure_is_not_forced_into_a_known_class(lab: Lab, error: str) -> None:
    seen = look(lab, "unknown", unfamiliar(error))
    unexplained(seen, error)

    tried = seen.package["investigation"]["hypotheses"]
    still_open = [h for h in tried if h["status"] == "unresolved" and h["source"] != "generic"]
    assert "schema_contract" in {h["failure_class"] for h in still_open}
    assert not any(h["status"] == "supported" for h in tried)

    missing = " ".join(seen.diagnosis["missing_checks"])
    assert "warehouse.schema.get" in missing and "data type" in missing
    assert error in missing and "no permitted read returns" in missing
    for name in ("report.html", "report.md"):
        assert "checkpoint history" not in seen.surfaces[name]


def test_none_established_yet_is_not_the_same_as_all_ruled_out(lab: Lab) -> None:
    seen = look(lab, "standing", unfamiliar(CHECKPOINT))
    [generic] = [h for h in seen.package["investigation"]["hypotheses"] if h["source"] == "generic"]
    assert generic["failure_class"] == "other" and generic["status"] == "unresolved"
    assert "ruled out" in generic["closure_reason"] and "cannot be settled" in generic["closure_reason"]
    reasons = " ".join(seen.diagnosis["grade_reasons"])
    assert "no known mechanism" in reasons and "all" not in reasons.split()


def test_the_place_of_the_failure_alone_is_not_a_cause(lab: Lab) -> None:

    def last_step(files: Files) -> None:
        batch = max(r["batch"] for r in files["pipeline_runs.json"]["runs"])
        runs = files["pipeline_runs.json"]["runs"]
        files["pipeline_runs.json"]["runs"] = [
            r for r in runs if not (r["batch"] == batch and r.get("status") in {"skipped", "upstream_failed"})
        ]

    unexplained(look(lab, "place", unfamiliar(CHECKPOINT, more=last_step)), CHECKPOINT)


def test_a_release_before_an_unfamiliar_failure_does_not_give_it_a_class(lab: Lab) -> None:
    kept = tuple(g for g in GONE if g != "deployments.json")
    seen = look(lab, "release", unfamiliar(LEASE, kept))
    unexplained(seen, LEASE)

    assert any(r["values"].get("target") == PRODUCER for r in seen.records("deployment_event"))


def test_a_schema_change_that_the_error_does_not_speak_of_is_not_its_cause(lab: Lab) -> None:
    kept = tuple(g for g in GONE if g != "schema_snapshots.json")
    seen = look(lab, "beside", unfamiliar(CHECKPOINT, kept))
    unexplained(seen, CHECKPOINT)
    [reading] = [
        h
        for h in seen.package["investigation"]["hypotheses"]
        if h["mechanism"] == "field_changed_at_source_reader_unchanged"
    ]
    assert reading["defining_observed"] and reading["status"] != "supported"


def test_decisive_evidence_gives_the_class_back(lab: Lab) -> None:
    whole = lab.investigate(files_for("contract_drift", "whole"), "whole")
    assert whole.diagnosis["failure_class"] == "schema_contract" and whole.diagnosis["cause_grade"] == "High"
    assert whole.diagnosis["leading_mechanism"] == "field_changed_at_source_reader_unchanged"

    def only_warehouse(files: Files) -> None:
        for name in ("contracts.json", "deployments.json", "api_attempts.jsonl"):
            files.pop(name, None)

    part = look(lab, "part", only_warehouse)
    assert part.diagnosis["failure_class"] == "schema_contract"
    assert part.diagnosis["cause_grade"] in {"Medium", "High"}


@pytest.mark.parametrize(
    ("error", "failure_class"),
    [
        ("Access Denied: User does not have permission bigquery.tables.getData on table", "auth_permissions"),
        ("java.lang.OutOfMemoryError: GC overhead limit exceeded", "infra_config"),
    ],
)
def test_a_familiar_error_keeps_its_class_with_the_same_records_removed(
    lab: Lab, error: str, failure_class: str
) -> None:
    seen = look(lab, "known", unfamiliar(error))
    assert seen.verdict == "REAL" and seen.diagnosis["failure_class"] == failure_class
    assert seen.diagnosis["leading_mechanism"]


RAISED = (
    "Traceback (most recent call last):\n"
    '  File "/opt/harbor/shape.py", line 41, in seal\n'
    f"RuntimeError: {CHECKPOINT}"
)
THROWN = f"java.lang.IllegalStateException: {LEASE}\n\tat com.harbor.Seal.close(Seal.java:112)"


@pytest.mark.parametrize(("error", "said"), [(RAISED, CHECKPOINT), (THROWN, LEASE)])
def test_an_exception_around_an_unfamiliar_message_does_not_make_it_a_code_defect(
    lab: Lab, error: str, said: str
) -> None:
    unexplained(look(lab, "raised", unfamiliar(error)), said)


@pytest.mark.parametrize(
    "error",
    [
        "java.lang.NullPointerException\n\tat com.harbor.Shape.apply(Shape.java:57)",
        "Traceback (most recent call last):\n"
        '  File "/opt/harbor/shape.py", line 41, in shape\n'
        "AttributeError: 'Frame' object has no attribute 'append'",
    ],
)
def test_an_error_of_the_program_itself_keeps_its_class(lab: Lab, error: str) -> None:
    seen = look(lab, "program", unfamiliar(error))
    assert seen.diagnosis["failure_class"] == "framework_defect" and seen.diagnosis["leading_mechanism"]
    assert seen.advice["proposed_change"] is None


def own_log(message: str) -> Callable[[Files], None]:

    def add(files: Files) -> None:
        run = next(r for r in files["pipeline_runs.json"]["runs"] if r.get("status") == "failed")
        files["api_attempts.jsonl"] = [
            {"ts": run["started_at"], "service": TASK, "severity": "ERROR", "message": message}
        ]

    return add


def test_an_error_that_says_nothing_known_is_looked_up_in_the_components_own_log(lab: Lab) -> None:
    told = look(
        lab,
        "told",
        unfamiliar(CHECKPOINT, more=own_log("java.lang.OutOfMemoryError: GC overhead limit exceeded")),
    )
    assert told.diagnosis["failure_class"] == "infra_config"
    assert "service_log" in {r["source_type"] for r in told.cited("caused")}

    silent = look(lab, "silent", unfamiliar(CHECKPOINT, more=own_log("shard 4 closed its checkpoint early")))
    unexplained(silent, CHECKPOINT)
    assert any("shard 4" in json.dumps(r["values"]) for r in silent.records("service_log"))


def planned(failure_class: str, *observations: str) -> dict[str, Any]:
    return {
        "check_order": [],
        "hypotheses": [
            {
                "description": "The shape of the input moved.",
                "failure_class": failure_class,
                "expected_observations": list(observations),
                "contradicting_observations": [],
                "check": {"capability": "data.profile.get", "resource": HARBOR.source_table},
            }
        ],
    }


@pytest.mark.parametrize(
    ("failure_class", "observations"),
    [
        ("schema_contract", ["task_failed_for_batch"]),
        ("schema_contract", ["task_failed_for_batch", "reader_unchanged_between_runs"]),
        ("schema_contract", ["config_change_before_failure"]),
        ("cosmic_interference", ["schema_field_removed"]),
    ],
)
def test_the_planner_cannot_give_a_failure_a_class_without_an_observation_of_it(
    lab: Lab, failure_class: str, observations: list[str]
) -> None:
    client = RoleScriptedClient({"planner": [planned(failure_class, *observations)]})
    seen = look(lab, "planned", unfamiliar(CHECKPOINT), client)
    unexplained(seen, CHECKPOINT)
    [role] = [r for r in seen.package["ai_contribution"]["roles"] if r["role"] == "planner"]
    assert role["details"]["proposed"] == [] and len(role["details"]["refused"]) == 1
    assert "cosmic" not in json.dumps(seen.diagnosis)


def test_a_planner_proposal_with_an_observation_of_its_class_stays_open_and_is_judged(lab: Lab) -> None:
    client = RoleScriptedClient({"planner": [planned("schema_contract", "schema_field_removed")]})
    seen = look(lab, "judged", unfamiliar(CHECKPOINT), client)
    unexplained(seen, CHECKPOINT)
    [kept] = [h for h in seen.package["investigation"]["hypotheses"] if h["source"] == "planner"]
    assert kept["status"] == "unresolved" and kept["failure_class"] == "schema_contract"


SILENCE = "refresh request timed out waiting for the reporting service"


def test_a_delivery_that_got_no_reply_is_told_from_a_step_that_only_failed_last(lab: Lab) -> None:

    def last_step(error: str) -> Callable[[Files], None]:
        def change(files: Files) -> None:
            run = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
            run["error"] = error

        return change

    seen = lab.investigate(files_for("refresh_failed", "delivery", last_step(SILENCE)), "delivery")
    assert seen.diagnosis["failure_class"] == "data_pipeline"
    assert seen.diagnosis["leading_mechanism"] == "downstream_step_failed_after_upstream_success"
    unexplained(
        lab.investigate(files_for("refresh_failed", "delivery2", last_step(QUORUM)), "delivery2"),
        QUORUM,
        HARBOR.refresh,
    )


def test_a_step_in_the_middle_that_gets_no_reply_points_at_the_service_it_called(lab: Lab) -> None:
    seen = look(lab, "called", unfamiliar("enrichment request to the geocoding service timed out"))
    assert seen.diagnosis["failure_class"] == "api_dependency"
    assert seen.diagnosis["cause_grade"] != "High" and seen.advice["proposed_change"] is None


@pytest.mark.parametrize(
    "error",
    [
        "refresh request timed out waiting for the reporting service",
        "no response from the BI server within 300 s",
        "TimeoutError: The read operation timed out",
        "the scoring endpoint did not respond",
    ],
)
def test_a_request_without_a_reply_is_read_in_other_words(error: str) -> None:
    assert "unanswered" in read_error(error).symptoms


@pytest.mark.parametrize(
    "error",
    [
        "Query timed out after 600 s",
        "lock wait timeout exceeded; try restarting transaction",
        "ExternalTaskSensor timed out: input partition count 3 of 4",
        "timed out waiting for partition 2026-12-14 of raw_orders",
        "could not connect to server: Connection timed out",
        "worker lost: heartbeat timed out",
    ],
)
def test_other_kinds_of_waiting_are_not_an_unanswered_request(error: str) -> None:
    assert "unanswered" not in read_error(error).symptoms


@pytest.mark.parametrize("resource", [True, 7, ["a", "b"]])
def test_an_alert_with_an_unreadable_resource_is_a_gap_and_not_a_crash(lab: Lab, resource: object) -> None:
    def change(files: Files) -> None:
        for alert in files["alerts.json"]["alerts"]:
            alert["resource"] = resource

    seen = look(lab, "resource", change)
    assert seen.verdict == "INCONCLUSIVE" and not seen.package["identity"]["degraded"]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        ("OperationalError: database is locked", "rejected"),
        (SILENCE, "supported"),
    ],
)
def test_a_rival_is_ruled_out_by_the_error_that_would_define_it(lab: Lab, error: str, status: str) -> None:

    def change(files: Files) -> None:
        run = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
        run["error"] = error

    seen = lab.investigate(files_for("refresh_failed", "ruled-out", change), "ruled-out")
    [rival] = [
        h
        for h in seen.package["investigation"]["hypotheses"]
        if h["mechanism"] == "downstream_step_failed_after_upstream_success"
    ]
    assert rival["status"] == status, rival["closure_reason"]
    assert rival["evidence_for"] if status == "supported" else rival["evidence_against"]


@pytest.mark.parametrize(
    "error",
    [
        "requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='bi.example', port=443): Read timed out.",
        "java.net.SocketTimeoutException: Read timed out",
        "urllib3.exceptions.MaxRetryError: Max retries exceeded (Caused by ReadTimeoutError('read timeout=30'))",
        "httpx.ReadTimeout: The read operation timed out",
    ],
)
def test_a_reply_that_never_came_is_not_a_broken_connection(lab: Lab, error: str) -> None:
    reading = read_error(error)
    assert "unanswered" in reading.symptoms and "connection" not in reading.categories

    def change(files: Files) -> None:
        run = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
        run["error"] = error

    seen = lab.investigate(files_for("refresh_failed", "no-reply", change), "no-reply")
    assert seen.diagnosis["failure_class"] == "data_pipeline"
    assert seen.diagnosis["leading_mechanism"] == "downstream_step_failed_after_upstream_success"


@pytest.mark.parametrize(
    "error",
    [
        "requests.exceptions.ConnectTimeout: connect timed out",
        "java.net.SocketTimeoutException: connect timed out while opening db-replica-7.internal:443",
        "Communications link failure: The driver has not received any packets. Read timed out",
        "Lost connection to MySQL server during query (read timeout)",
        "dial tcp 10.0.0.7:5432: i/o timeout",
        "requests.exceptions.ConnectionError: Max retries exceeded: connection refused",
    ],
)
def test_a_connection_that_failed_stays_one(error: str) -> None:
    reading = read_error(error)
    assert "connection" in reading.categories and "unanswered" not in reading.symptoms
