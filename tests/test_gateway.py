import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from tests.helpers import CUTOFF, Case, make_case, make_settings
from tracer.common.ids import new_attempt_id
from tracer.domain.base import SourceOutcome
from tracer.domain.evidence import TimeWindow
from tracer.gateway.adapters.base import AdapterResult, ReadQuery
from tracer.gateway.adapters.bundle import BLOCKED_NAME


async def walk(case: Case) -> None:
    await case.read("alert.get", "alert stream")
    await case.read("lineage.list", "zephyr-sales-dashboard")
    await case.read("lineage.list", "zephyr_publish_orders")
    await case.read("lineage.list", "zephyr_stage_orders")
    await case.read("lineage.list", "zephyr_raw_orders")


@pytest.fixture
def golden(tmp_path: Path, migrator_engine: Engine, gateway_db: Engine) -> Case:
    return make_case(tmp_path, "golden", migrator_engine, gateway_db)


async def test_alert_stream_returns_sanitised_evidence_with_stable_ids(golden: Case) -> None:
    first = await golden.read("alert.get", "alert stream")
    assert first.source_status.outcome is SourceOutcome.ok
    assert [r.evidence_id for r in first.records] == ["E1", "E2"]
    assert {h.display_name for h in first.new_handles} == {"zephyr-sales-dashboard", "zephyr_stage_orders"}
    again = await golden.read("alert.get", "alert stream")
    assert again.cost.cache_hit
    assert [r.evidence_id for r in again.records] == ["E1", "E2"]


async def test_evidence_ids_are_stable_across_distinct_reads(golden: Case) -> None:
    first = await golden.read("alert.get", "alert stream")
    other = await golden.read("alert.get", "alert stream", limit=19)
    assert [r.evidence_id for r in other.records] == [r.evidence_id for r in first.records]


async def test_discovery_chain_reaches_source_table_and_repo_file(golden: Case) -> None:
    await walk(golden)
    runs = await golden.read("runs.list", "zephyr_stage_orders")
    assert runs.records[-1].values["status"] == "failed"
    job = await golden.read("warehouse.job.get", "zjob-0900-stage")
    assert job.records[0].values["error"]["field"] == "net_cents"
    path = "zephyr-finance-models:models/orders_stage.sql"
    assert path in golden.handles
    code = await golden.read(
        "repo.file_at_revision", path, known_revision="rev-zfm-77", parameters={"line": 16}
    )
    assert "src.net_cents" in (code.records[0].excerpt or "")


async def test_native_identity_never_in_responses(golden: Case) -> None:
    response = await golden.read("alert.get", "alert stream")
    dumped = response.model_dump_json()
    assert "native_identity" not in dumped
    assert golden.bundle_handle not in dumped
    assert "eval/cases" not in dumped and str(Path.cwd()) not in dumped


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"capability": "sql.run"}, "not in the catalogue"),
        ({"capability": "warehouse.job.get"}, "not allowed for"),
        ({"limit": 500}, "limit must be between"),
        (
            {"time_window": TimeWindow(start=CUTOFF - timedelta(hours=1), end=CUTOFF + timedelta(hours=1))},
            "past the data cutoff",
        ),
        ({"time_window": TimeWindow(start=CUTOFF - timedelta(days=30), end=CUTOFF)}, "maximum lookback"),
        ({"time_window": TimeWindow(start=CUTOFF, end=CUTOFF - timedelta(hours=1))}, "empty or reversed"),
        ({"parameters": {"url": "http://evil.example"}}, "may not be supplied"),
        ({"parameters": {"run_id": "x"}}, "not accepted"),
    ],
)
async def test_scope_denials_before_any_source_access(
    golden: Case, overrides: dict[str, Any], reason: str
) -> None:
    calls: list[ReadQuery] = []

    class Spy:
        def read(self, query: ReadQuery) -> AdapterResult:
            calls.append(query)
            return AdapterResult(SourceOutcome.ok)

    golden.service.adapters.drop(golden.bundle_handle)
    golden.service.adapter_factory = lambda _: Spy()
    payload: dict[str, Any] = {
        "incident_id": golden.incident_id,
        "run_id": golden.run_id,
        "attempt_id": new_attempt_id(),
        "capability": "alert.get",
        "resource_handle": golden.handles["alert stream"].handle,
        "limit": 5,
    }
    payload.update(
        {k: (v.model_dump(mode="json") if hasattr(v, "model_dump") else v) for k, v in overrides.items()}
    )
    response = await golden.service.read(payload)
    assert response.source_status.outcome is SourceOutcome.denied
    assert reason in (response.denial_reason or "")
    assert calls == []


async def test_worker_supplied_project_path_or_url_fields_are_denied(golden: Case) -> None:
    for extra in ({"project": "other-project"}, {"url": "http://169.254.169.254/"}, {"path": "/etc/passwd"}):
        payload = {
            "incident_id": golden.incident_id,
            "run_id": golden.run_id,
            "attempt_id": new_attempt_id(),
            "capability": "alert.get",
            "resource_handle": golden.handles["alert stream"].handle,
            "limit": 5,
            **extra,
        }
        response = await golden.service.read(payload)
        assert response.source_status.outcome is SourceOutcome.denied
        assert "policy_denied" in (response.denial_reason or "")


async def test_handle_from_other_incident_is_denied(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, golden: Case
) -> None:
    other = make_case(tmp_path / "second", "a1_no_contract", migrator_engine, gateway_db)
    payload = {
        "incident_id": golden.incident_id,
        "run_id": golden.run_id,
        "attempt_id": new_attempt_id(),
        "capability": "alert.get",
        "resource_handle": other.handles["alert stream"].handle,
        "limit": 5,
    }
    response = await golden.service.read(payload)
    assert response.source_status.outcome is SourceOutcome.denied
    assert "does not exist for this incident" in (response.denial_reason or "")


async def test_denials_are_logged_and_not_counted_as_source_attempts(
    golden: Case, migrator_engine: Engine
) -> None:
    await golden.read("alert.get", "alert stream", limit=500)
    with migrator_engine.connect() as connection:
        row = connection.execute(
            text("select outcome, physical from attempts where run_id = :r"), {"r": golden.run_id}
        ).one()
    assert row[0] == "denied" and row[1] == 0


async def test_source_attempt_budget_is_enforced(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    settings = make_settings(tmp_path, budget={"source_attempts": 2})
    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, settings=settings)
    await case.read("alert.get", "alert stream")
    await case.read("alert.get", "alert stream", limit=10)
    third = await case.read("alert.get", "alert stream", limit=11)
    assert third.source_status.outcome is SourceOutcome.denied
    assert "budget exhausted" in (third.denial_reason or "")


async def test_run_must_be_running_and_inside_deadline(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    late = make_case(
        tmp_path / "a",
        "golden",
        migrator_engine,
        gateway_db,
        deadline=datetime.now(UTC) + timedelta(seconds=30),
    )
    response = await late.read("alert.get", "alert stream")
    assert "deadline reserve" in (response.denial_reason or "")
    with migrator_engine.begin() as connection:
        connection.execute(text("update runs set status = 'completed' where run_id = :r"), {"r": late.run_id})
    response = await late.read("alert.get", "alert stream")
    assert "reads are only served to running runs" in (response.denial_reason or "")


async def test_unsupported_when_bundle_lacks_source(golden: Case) -> None:
    await walk(golden)
    response = await golden.read("quota.get", "zephyr-orders-producer")
    assert response.source_status.outcome is SourceOutcome.unsupported
    assert response.records == []
    assert "not present" in (response.source_status.coverage_note or "")


async def test_empty_is_distinct_from_unsupported(golden: Case) -> None:
    await walk(golden)
    response = await golden.read("service_health.list", "zephyr-orders-producer")
    assert response.source_status.outcome is SourceOutcome.empty


async def test_truncated_reads_report_pagination_incomplete_and_page(golden: Case) -> None:
    await walk(golden)
    first = await golden.read("runs.list", "zephyr_stage_orders", limit=2)
    assert first.source_status.outcome is SourceOutcome.pagination_incomplete
    assert first.truncated and first.next_page_token == "p2"
    second = await golden.read("runs.list", "zephyr_stage_orders", limit=2, page_token="p2")
    assert second.records[0].evidence_id != first.records[0].evidence_id


async def test_timeout_outcome_and_retry_counted(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    class Slow:
        def read(self, query: ReadQuery) -> AdapterResult:
            import time

            time.sleep(0.3)
            return AdapterResult(SourceOutcome.ok)

    settings = make_settings(tmp_path, budget={"request_timeout_s": 0.05})
    case = make_case(
        tmp_path, "golden", migrator_engine, gateway_db, settings=settings, adapter_factory=lambda _: Slow()
    )
    response = await case.read("alert.get", "alert stream")
    assert response.source_status.outcome is SourceOutcome.timeout
    assert response.cost.attempts == 2


async def test_records_after_cutoff_are_invisible(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    def add_future(path: Path) -> None:
        file = path / "api_attempts.jsonl"
        file.write_text(
            file.read_text()
            + json.dumps(
                {
                    "ts": "2026-12-14T10:30:00Z",
                    "service": "zephyr-orders-producer",
                    "status": 500,
                    "attempt": 9,
                    "message": "future",
                    "request_id": "rq-f",
                }
            )
            + "\n"
        )

    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, mutate=add_future)
    await walk(case)
    response = await case.read("logs.query", "zephyr-orders-producer")
    assert all(r.values.get("template") != "future" for r in response.records)


async def test_unknown_fields_produce_coverage_note_not_crash(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    def add_field(path: Path) -> None:
        file = path / "catalog.json"
        data = json.loads(file.read_text())
        data["assets"][0]["surprise_field"] = "x"
        file.write_text(json.dumps(data))

    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, mutate=add_field)
    await walk(case)
    response = await case.read("asset.get", "zephyr-sales-dashboard")
    assert response.records and "surprise_field" not in response.records[0].values
    assert any("surprise_field" in note for note in response.coverage_notes)


async def test_corrupt_file_is_unavailable_with_note(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    def corrupt(path: Path) -> None:
        (path / "contracts.json").write_text("{not json")

    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, mutate=corrupt)
    await walk(case)
    response = await case.read("contract.get", "zephyr_raw_orders")
    assert response.source_status.outcome is SourceOutcome.unavailable
    assert "unreadable" in (response.source_status.coverage_note or "")


async def test_bad_encoding_oversize_symlink_and_archive_are_rejected(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    def break_things(path: Path) -> None:
        (path / "policy.json").write_bytes(b"\xff\xfe\x00bad")
        data = json.loads((path / "freshness.json").read_text())
        data["samples"][0]["state"] = "x" * 200000
        (path / "freshness.json").write_text(json.dumps(data))
        os.symlink("/etc/hostname", path / "contracts.json.link")
        (path / "contracts.json").unlink()
        os.symlink("/etc/hostname", path / "contracts.json")
        (path / "bundle.zip").write_bytes(b"PK")

    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, mutate=break_things)
    await walk(case)
    policy = await case.read("policy.get", "zephyr-sales-dashboard")
    assert policy.source_status.outcome is SourceOutcome.unavailable and "encoding" in (
        policy.source_status.coverage_note or ""
    )
    fresh = await case.read("metrics.query", "zephyr-sales-dashboard")
    assert any("oversized" in note for note in fresh.coverage_notes)
    assert all(len(r.values.get("state", "")) < 100 for r in fresh.records)
    contract = await case.read("contract.get", "zephyr_raw_orders")
    assert contract.source_status.outcome is SourceOutcome.unavailable and "symlink" in (
        contract.source_status.coverage_note or ""
    )


async def test_answer_key_named_files_are_never_read(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    def hide(path: Path) -> None:
        (path / "expected_answer.json").write_text(json.dumps({"cause": "LEAK-MARKER"}))

    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, mutate=hide)
    await walk(case)
    for name in ("alert.get",):
        response = await case.read(name, "alert stream")
        assert "LEAK-MARKER" not in response.model_dump_json()


@pytest.mark.parametrize(
    ("name", "blocked"),
    [
        ("expected.json", True),
        ("key.json", True),
        ("case/answers/c1.json", True),
        ("expected_root_cause.txt", True),
        ("ground-truth.yaml", True),
        ("scoring_key.csv", True),
        ("expired-key", False),
        ("logs/api-key-rotation.log", False),
        ("expected_runs.csv", False),
        ("duplicate_keys.json", False),
    ],
)
def test_only_names_that_promise_the_answer_are_refused(name: str, blocked: bool) -> None:
    assert bool(BLOCKED_NAME.search(name)) is blocked


async def test_secrets_pii_and_injection_are_masked_everywhere(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    case = make_case(tmp_path, "a5_injection", migrator_engine, gateway_db)
    await walk(case)
    response = await case.read("logs.query", "zephyr-orders-producer")
    dumped = response.model_dump_json()
    for planted in ("AKIAABCDEFGHIJKLMNOP", "abcdefghijklmnop1234567890ABCDEF", "jane.doe@example.org"):
        assert planted not in dumped
    flagged = [r for r in response.records if r.flags]
    assert flagged and flagged[0].excerpt is None and flagged[0].excerpt_omitted_reason
    assert response.injection_flags
    assert "[FLAGGED-TEXT-1]" in json.dumps(flagged[0].values)
    with case.engine.connect() as connection:
        stored = connection.execute(text("select * from evidence")).fetchall()
        attempts = connection.execute(text("select * from attempts")).fetchall()
    blob = json.dumps([[str(c) for c in row] for row in [*stored, *attempts]])
    for planted in ("AKIAABCDEFGHIJKLMNOP", "abcdefghijklmnop1234567890ABCDEF", "jane.doe@example.org"):
        assert planted not in blob


async def test_collapse_groups_identical_templates_keeping_statuses(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    case = make_case(tmp_path, "a4_late_source", migrator_engine, gateway_db)
    await walk(case)
    response = await case.read("logs.query", "zephyr-orders-producer")
    by_status = {r.values["status"]: r.values for r in response.records}
    assert by_status[503]["count"] == 2 and by_status[429]["count"] == 2
    assert by_status[503]["attempts"] == [2, 4]


async def test_adapter_exception_is_contained(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine
) -> None:
    class Broken:
        def read(self, query: ReadQuery) -> AdapterResult:
            raise RuntimeError("boom")

    case = make_case(tmp_path, "golden", migrator_engine, gateway_db, adapter_factory=lambda _: Broken())
    response = await case.read("alert.get", "alert stream")
    assert response.source_status.outcome is SourceOutcome.unavailable
    assert asyncio.iscoroutinefunction(case.service.read)
