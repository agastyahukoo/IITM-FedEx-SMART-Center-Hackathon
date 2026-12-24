import copy
import shutil
from collections.abc import Callable
from datetime import UTC
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from eval.inprocess import ROOT
from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for
from tracer.common.timeutil import parse_ts
from tracer.domain.evidence import Evidence
from tracer.gateway.sanitise.collapse import collapse
from tracer.ingest.convert import convert
from tracer.ingest.formats import Collected
from tracer.ingest.generic import logs
from tracer.worker.analysis.calls import Batches, belongs, calls_in, select_calls
from tracer.worker.analysis.facts import FactResult
from tracer.worker.stages.diagnose import ClaimBuilder

Row = dict[str, Any]
DAY = "2026-12-14"
FAILED_AT = f"{DAY}T09:01:30Z"
API = "api_attempts.jsonl"


def call(ts: str, status: int, **values: Any) -> Row:
    row = {"ts": f"{DAY}T{ts}", "service": HARBOR.producer, "batch": "09:00", "status": status, "attempt": 1}
    row |= {"message": "ok" if status < 400 else "dependency unavailable, retry later", "request_id": "rq-9"}
    return {k: v for k, v in (row | values).items() if v is not None}


def look(lab: Lab, change: Callable[[Files], None], name: str, mode: str = "late_source") -> Investigated:
    return lab.investigate(files_for(mode, name, change), name)


def adding(*rows: Row) -> Callable[[Files], None]:
    return lambda files: files[API].extend(rows)


def times_of(record: Row) -> list[str]:
    values = record["values"]
    samples = values.get("samples") or []
    return [s["time"] for s in samples] or [record["event_time"]]


def cites_status(seen: Investigated, status: int) -> bool:
    return any(
        r["source_type"] == "service_log" and r["values"]["status"] == status
        for relation in ("caused", "observed")
        for r in seen.cited(relation)
    )


def test_the_correlated_errors_of_the_batch_explain_it(lab: Lab) -> None:
    seen = look(lab, lambda files: None, "plain-errors")
    assert (seen.verdict, seen.diagnosis["failure_class"]) == ("REAL", "api_dependency")
    assert seen.diagnosis["cause_grade"] == "Medium" and cites_status(seen, 503) and cites_status(seen, 429)
    for claim in seen.claims("caused"):
        assert claim["cause_time"] is None or claim["cause_time"] <= FAILED_AT


@pytest.mark.parametrize(
    "extra",
    [
        call("08:59:35Z", 200, batch="08:30"),
        call("08:59:35Z", 200, batch=f"{DAY}T08:30:00Z"),
        call("09:59:35+01:00", 200, batch="08:30"),
        call("08:59:35Z", 200, batch="08:30", request_id="rq-3"),
        call("08:59:35Z", 200, batch=f"{DAY}T10:00:00+01:30"),
    ],
    ids=["short", "full", "offset", "reused id", "batch with offset"],
)
def test_a_success_of_another_batch_changes_nothing(lab: Lab, extra: Row) -> None:
    plain = look(lab, lambda files: None, "steady-diagnosis")
    seen = look(lab, adding(extra), "steady-diagnosis")
    for field in ("failure_class", "cause_grade"):
        assert seen.diagnosis[field] == plain.diagnosis[field]
    assert seen.diagnosis["failure_class"] == "api_dependency" and not cites_status(seen, 200)
    meanings = [[(c["relation"], c["mechanism_fact"]) for c in s.diagnosis["claims"]] for s in (plain, seen)]
    assert meanings[0] == meanings[1]


@pytest.mark.parametrize("offset", ["Z", "+01:00"])
@pytest.mark.parametrize("batch", ["09:30", f"{DAY}T09:30:00Z"])
def test_errors_after_the_failure_cannot_explain_it(lab: Lab, batch: str, offset: str) -> None:
    hour = "09" if offset == "Z" else "10"

    def change(files: Files) -> None:
        for minute, row in enumerate(files[API], 10):
            row |= {"ts": f"{DAY}T{hour}:{minute}:00{offset}", "batch": batch}

    seen = look(lab, change, "later-errors")
    assert seen.verdict == "REAL"
    assert not any(cites_status(seen, s) for s in (429, 503))
    assert "status 429" not in str(seen.diagnosis["root_cause_statement"])
    assert not any(c["mechanism_fact"] == "rate_limit_events_seen" for c in seen.diagnosis["claims"])
    assert seen.diagnosis["cause_grade"] != "High"


@pytest.mark.parametrize("batch", ["09:00", None])
def test_later_errors_of_the_same_batch_stay_later(lab: Lab, batch: str | None) -> None:

    def change(files: Files) -> None:
        for minute, row in enumerate(files[API], 10):
            row |= {"ts": f"{DAY}T09:{minute}:00Z", "batch": batch}
            if batch is None:
                del row["batch"]

    seen = look(lab, change, "same-batch-later")
    assert not any(cites_status(seen, s) for s in (429, 503))
    assert not any(c["mechanism_fact"] == "rate_limit_events_seen" for c in seen.diagnosis["claims"])


def test_mixed_batches_are_told_apart_after_aggregation(lab: Lab) -> None:

    def change(files: Files) -> None:
        extra = []
        for n, (batch, ts) in enumerate(
            (("08:30", "08:25:00Z"), ("09:30", "09:10:00Z"), ("09:30", "09:11:00Z"))
        ):
            extra.append(call(ts, 503, batch=batch, request_id=f"other-{n}"))
        files[API].extend(extra)

    seen = look(lab, change, "mixed-batches")
    assert seen.diagnosis["failure_class"] == "api_dependency" and seen.diagnosis["cause_grade"] == "Medium"
    cited = [
        r for rel in ("caused", "observed") for r in seen.cited(rel) if r["source_type"] == "service_log"
    ]
    assert cited
    for record in cited:
        assert record["values"]["batch"] == "09:00"
        assert all(f"{DAY}T08:56" <= t <= f"{DAY}T09:00" for t in times_of(record)), record
    said = next(c for c in seen.diagnosis["claims"] if c["mechanism_fact"] == "rate_limit_events_seen")
    assert "4 " in said["statement"] and "08:56:10" in said["statement"] and "08:59:03" in said["statement"]


def retry_series(success: Row) -> Callable[[Files], None]:
    def change(files: Files) -> None:
        attempts = files[API]
        for previous, current in zip(attempts, attempts[1:], strict=False):
            current["retry_of"] = previous["request_id"]
        attempts.append(success)

    return change


def test_a_proven_retry_before_the_failure_counts_against_the_api(lab: Lab) -> None:
    seen = look(lab, retry_series(call("08:59:35Z", 200, request_id="rq-3", attempt=5)), "healed-call")
    assert seen.diagnosis["failure_class"] != "api_dependency"


def test_an_explicit_link_proves_a_retry_under_a_new_request_id(lab: Lab) -> None:
    linked = call("08:59:35Z", 200, request_id="rq-77", retry_of="rq-3", attempt=5)
    assert look(lab, retry_series(linked), "linked-call").diagnosis["failure_class"] != "api_dependency"


@pytest.mark.parametrize("request_id", ["rq-other", None])
def test_another_request_of_the_batch_proves_no_retry(lab: Lab, request_id: str | None) -> None:
    seen = look(lab, adding(call("08:59:35Z", 200, request_id=request_id, attempt=5)), "unlinked-call")
    assert seen.diagnosis["failure_class"] == "api_dependency"
    said = str(seen.package["investigation"]) + str(seen.diagnosis)
    assert "no shared request" in said


def test_a_success_after_the_failure_is_a_later_observation(lab: Lab) -> None:
    seen = look(lab, adding(call("09:20:00Z", 200, request_id="rq-3", attempt=5)), "back-later")
    assert (seen.verdict, seen.diagnosis["failure_class"]) == ("REAL", "api_dependency")
    assert seen.diagnosis["cause_grade"] == "Medium" and not cites_status(seen, 200)


def test_missing_batch_and_request_fields_fall_back_to_the_time_window(lab: Lab) -> None:
    def change(files: Files) -> None:
        for row in files[API]:
            del row["batch"], row["request_id"]

    seen = look(lab, change, "bare-calls")
    assert seen.diagnosis["failure_class"] == "api_dependency" and cites_status(seen, 503)
    assert "name no batch" in str(seen.package["investigation"]["coverage_gaps"])


@pytest.mark.parametrize("order", [(0, 1, 2, 3, 4), (4, 3, 2, 1, 0), (2, 4, 0, 3, 1)])
def test_the_order_of_the_calls_makes_no_difference(lab: Lab, order: tuple[int, ...]) -> None:
    def change(files: Files) -> None:
        rows = [*files[API], call("08:59:35Z", 200, batch="08:30")]
        files[API] = [copy.deepcopy(rows[i]) for i in order]

    seen = look(lab, change, "shuffled-calls")
    assert (seen.diagnosis["failure_class"], seen.diagnosis["cause_grade"]) == ("api_dependency", "Medium")


SHOT = "schema_snapshots.json"


def late_snapshot(files: Files) -> None:
    files[SHOT]["snapshots"][-1]["captured_at"] = f"{DAY}T09:04:00Z"


def undated(files: Files) -> None:
    late_snapshot(files)
    files["contracts.json"]["contracts"] = []
    files["deployments.json"]["deployments"] = [
        d for d in files["deployments.json"]["deployments"] if d["target"] != HARBOR.producer
    ]
    for manifest in files["batch_manifests.json"]["manifests"]:
        manifest.pop("producer_revision", None)


def test_a_snapshot_taken_after_the_failure_proves_nothing_about_it(lab: Lab) -> None:
    seen = look(lab, undated, "late-snapshot", "contract_drift")
    assert seen.verdict == "REAL"
    shots = [r for r in seen.cited("caused") if r["source_type"] == "schema_snapshot"]
    assert all(r["event_time"] <= f"{DAY}T09:02:05Z" for r in shots)
    assert seen.diagnosis["cause_grade"] != "High"
    assert "after the failure" in str(seen.package["investigation"]["coverage_gaps"])


def test_an_established_effective_time_lets_a_later_snapshot_count(lab: Lab) -> None:
    seen = look(lab, late_snapshot, "dated-snapshot", "contract_drift")
    assert seen.diagnosis["failure_class"] == "schema_contract" and seen.diagnosis["cause_grade"] == "High"
    for claim in seen.claims("caused"):
        assert claim["cause_time"] is None or claim["cause_time"] < f"{DAY}T09:02:05Z"


def test_no_claim_is_dated_with_the_time_of_the_failure_it_explains(lab: Lab) -> None:

    def change(files: Files) -> None:
        run = next(r for r in files["pipeline_runs.json"]["runs"] if r["status"] == "failed")
        run["error"] = "MemoryError: worker exceeded its memory limit of 2048 MB"
        manifest = files["batch_manifests.json"]["manifests"][-1]
        manifest |= {"partitions_arrived": 12, "count_check": "passed"}
        files[API] = []

    seen = look(lab, change, "undated-cause")
    claims = seen.claims("caused")
    assert claims and all(c["cause_time"] is None for c in claims)


TARGET = parse_ts(f"{DAY}T09:00:00Z")
END = parse_ts(FAILED_AT)


def log_record(rows: list[Row], number: int = 1, offset: str = "Z", complete: bool = True) -> Evidence:
    samples = [{"time": f"{DAY}T{r['ts']}", **{k: v for k, v in r.items() if k != "ts"}} for r in rows]
    status = samples[0].pop("status")
    return Evidence(
        evidence_id=f"E{number}",
        incident_id="i",
        capability="logs.query",
        source_type="service_log",
        locator={"file": API, "index": 0, "indices": list(range(len(rows)))},
        origin_key=f"log:{number}",
        event_time=parse_ts(samples[0]["time"]),
        original_offset=offset,
        retrieval_time=END,
        values={"service": "api", "status": status, "samples": samples, "samples_complete": complete},
        sha256="0" * 64,
    )


def known(*clock_times: str, finished: dict[str, str] | None = None, zone: str | None = None) -> Batches:
    zones = (UTC,) if zone is None else (UTC, ZoneInfo(zone))
    ends = {parse_ts(f"{DAY}T{b}Z"): parse_ts(f"{DAY}T{e}Z") for b, e in (finished or {}).items()}
    return Batches(TARGET, frozenset({TARGET, *(parse_ts(f"{DAY}T{c}Z") for c in clock_times)}), zones, ends)


@pytest.mark.parametrize(
    ("label", "offset", "batches", "expected"),
    [
        ("09:00", "+00:00", known("08:30"), "this"),
        ("08:30", "+00:00", known("08:30"), "other"),
        ("07:15", "+00:00", known("08:30"), "other"),
        (None, "+00:00", known("08:30"), "unstated"),
        (f"{DAY}T09:00:00Z", "+01:00", known("08:00"), "this"),
        (f"{DAY}T10:00:00+01:00", "+00:00", known("08:00"), "this"),
        (f"{DAY}T09:00:00+01:00", "+00:00", known("08:00"), "other"),
        ("09:00+01:00", "+00:00", known("08:00"), "other"),
        ("09:00", "+01:00", known("08:00"), "unstated"),
        ("09:00", "+01:00", known("08:00", finished={"08:00": "08:10"}), "this"),
        ("14:30", "+00:00", known("08:00", zone="Asia/Kolkata"), "this"),
        ("not a batch", "+00:00", known("08:30"), "unstated"),
        (f"{DAY}", "+00:00", known("08:30"), "unstated"),
        ("2026-12-13", "+00:00", known("08:30"), "other"),
    ],
)
def test_a_batch_label_is_resolved_only_when_it_is_unambiguous(
    label: str | None, offset: str, batches: Batches, expected: str
) -> None:
    only = calls_in(log_record([{"ts": "08:58:00Z", "status": 503, "batch": label}], offset=offset))[0]
    assert belongs(only, batches) == expected


def test_an_incomplete_sample_supports_no_statement_about_all_calls() -> None:
    rows = [
        {"ts": f"08:5{n}:00Z", "status": 503, "batch": "09:00", "request_id": f"rq-{n}"} for n in range(3)
    ]
    whole = select_calls([log_record(rows)], known("08:30"), END)
    part = select_calls([log_record(rows, complete=False)], known("08:30"), END)
    assert whole.complete and not whole.notes()
    assert not part.complete and "longer than the sample read" in " ".join(part.notes())


@pytest.mark.parametrize(
    ("later", "healed"),
    [
        ({"request_id": "rq-1"}, True),
        ({"request_id": "rq-2"}, False),
        ({"request_id": None}, False),
        ({"request_id": "rq-2", "retry_of": "rq-1"}, True),
        ({"request_id": "rq-2", "trace_id": "t-1"}, True),
        ({"request_id": "rq-1", "batch": "08:30"}, False),
        ({"request_id": "rq-1", "ts": "09:05:00Z"}, False),
    ],
)
def test_only_a_later_try_of_the_same_request_is_a_recovery(later: Row, healed: bool) -> None:
    failed = {"ts": "08:58:00Z", "status": 503, "batch": "09:00", "request_id": "rq-1", "trace_id": "t-1"}
    good = {"ts": "08:59:00Z", "status": 200, "batch": "09:00"} | later
    chosen = select_calls([log_record([failed]), log_record([good], 2)], known("08:30"), END)
    assert (chosen.healed() is not None) is healed


def test_a_busy_log_stays_bounded_and_keeps_the_batch_of_every_call() -> None:
    rows = [(n, "slow down", f"{n:05d}", {"service": "api", "batch": f"b{n % 40}"}) for n in range(400)]
    groups = collapse(rows, ("service",), (), ("batch",), ("batch", 12))
    assert len(groups) == 13
    shared = [g for g in groups if g.split_value is None]
    assert len(shared) == 1 and len({s["batch"] for s in shared[0].samples}) == 28
    assert sum(len(g.samples) for g in groups) == 400


def test_an_export_keeps_the_request_ids_it_has_and_invents_none() -> None:
    rows = [
        {"timestamp": f"{DAY}T08:58:00Z", "service": "api", "message": "HTTP 503", "requestId": "rq-1"},
        {"timestamp": f"{DAY}T08:59:00Z", "service": "api", "message": "HTTP 200", "retry_of": "rq-1"},
    ]
    into = Collected()
    logs(rows, "calls.json", into)
    assert [e.get("request_id") for e in into.logs] == ["rq-1", None]
    assert into.logs[1]["retry_of"] == "rq-1"


def established_cause(seen: Investigated) -> dict[str, Any]:
    [cause] = seen.claims("caused")
    assert cause["status"] == "established", cause["validator_results"]
    assert "Suspected" not in seen.diagnosis["root_cause_statement"]
    return cause


def test_a_measurement_of_the_wrong_output_is_taken_after_it_and_still_shows_it(lab: Lab) -> None:
    base = lab.root / "measured"
    shutil.copytree(ROOT / "eval/blind/bundles/sq_fanout_after_commit", base / "bundles/measured")
    seen = lab.run_folder(base, "measured")
    assert seen.diagnosis["leading_mechanism"] == "query_change_altered_output"
    assert established_cause(seen)["cause_time"] is None


@pytest.mark.parametrize("started", ["09:01:00Z", "09:15:00Z"])
def test_an_input_that_was_not_ready_is_a_cause_from_the_start_of_the_run(lab: Lab, started: str) -> None:

    def change(files: Files) -> None:
        runs = [r for r in files["pipeline_runs.json"]["runs"] if r["run_id"] == "sched-0900"]
        publish, refresh = (next(r for r in runs if r["task"] == t) for t in (HARBOR.publish, HARBOR.refresh))
        publish |= {"started_at": f"{DAY}T{started}", "ended_at": f"{DAY}T09:20:00Z"}
        refresh["error"] = "Not found: partition 2026-12-14T09:00 of table harbor_tolls"

    seen = look(lab, change, "not-ready", "refresh_failed")
    assert seen.diagnosis["leading_mechanism"] == "input_not_ready_when_run_started"
    assert established_cause(seen)["cause_time"] == f"{DAY}T09:09:00Z"


def test_the_jobs_own_last_words_do_not_come_after_its_failure(lab: Lab) -> None:
    base = lab.root / "last-words"
    convert(ROOT / "eval/blind6/folders/q05_infra_config", base / "bundles/last-words")
    seen = lab.run_folder(base, "last-words")
    assert seen.diagnosis["leading_mechanism"] == "configuration_regression"
    cause = established_cause(seen)
    assert cause["cause_time"] is None and "service_log" in {r["source_type"] for r in seen.cited("caused")}


def test_late_lines_in_the_jobs_own_log_explain_nothing(lab: Lab) -> None:
    folder = lab.root / "late-folder"
    shutil.copytree(ROOT / "eval/blind6/folders/q05_infra_config", folder)
    log = folder / "logs/join_sessions.log"
    text = log.read_text()
    assert text.count(" 01:43:5") == 2 == text.count("ERROR")
    log.write_text(text.replace(" 01:43:5", " 02:23:5"))
    base = lab.root / "late-words"
    convert(folder, base / "bundles/late-words")
    seen = lab.run_folder(base, "late-words")
    assert "service_log" not in {
        r["source_type"] for c in seen.diagnosis["claims"] for r in cited_by(seen, c)
    }
    assert seen.diagnosis["cause_grade"] != "High"


def cited_by(seen: Investigated, claim: dict[str, Any]) -> list[dict[str, Any]]:
    return [seen.record(i) for i in claim["supporting_ids"] if i.startswith("E")]


SAMPLED = f"{DAY}T09:20:00Z"


@pytest.mark.parametrize(
    ("batch", "dated"),
    [(f"{DAY}T09:00:00Z", None), (f"{DAY}T08:30:00Z", None), (f"{DAY}T09:30:00Z", SAMPLED), (None, SAMPLED)],
)
def test_only_a_measurement_that_names_the_batch_is_free_of_the_order(
    batch: str | None, dated: str | None
) -> None:
    sample = SimpleNamespace(
        evidence_id="E7", source_type="metric_sample", event_time=parse_ts(SAMPLED), values={"batch": batch}
    )
    facts = SimpleNamespace(
        failing_run=lambda: None,
        service_failure=lambda: None,
        failing_jobs=lambda: [],
        error_sources=lambda: [],
        target_batch=lambda: TARGET,
    )
    state = SimpleNamespace(locations={}, signal_kind="metric_anomaly")
    context = SimpleNamespace(book=SimpleNamespace(items={"E7": sample}))
    inputs: tuple[Any, Any, Any] = (context, state, facts)
    builder = ClaimBuilder(*inputs, None)
    assert builder.mechanism_time(FactResult(True, ["E7"])) == (parse_ts(dated) if dated else None)
