from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from tests.helpers import make_case, make_context, make_settings
from tests.test_investigate import make_deps
from tracer.common.settings import Settings
from tracer.db.queue import ClaimedRun
from tracer.model.client import ModelClient
from tracer.worker import main
from tracer.worker.main import execute


async def run_case(
    tmp_path: Path,
    name: str,
    migrator: Engine,
    gateway: Engine,
    worker: Engine,
    model: ModelClient | None = None,
    settings: Settings | None = None,
):
    case = make_case(tmp_path, name, migrator, gateway)
    ctx = make_context(case, worker, settings)
    with worker.begin() as connection:
        row = connection.execute(
            text("select data_cutoff, deadline from runs where run_id = :r"), {"r": case.run_id}
        ).one()
    run = ClaimedRun(case.run_id, case.incident_id, row[0], row[1], "tok", None, {}, {}, None, None, False)
    await execute(ctx.settings, worker, ctx.gateway, make_deps(model), run)
    with migrator.connect() as connection:
        content = connection.execute(
            text("select content from packages where incident_id = :i"), {"i": case.incident_id}
        ).scalar_one()
        events = (
            connection.execute(
                text("select type from run_events where run_id = :r order by seq"), {"r": case.run_id}
            )
            .scalars()
            .all()
        )
    return content, events


async def test_golden_run_publishes_a_high_grade_package(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    content, events = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db)
    assert content["diagnosis"]["cause_grade"] == "High"
    assert content["observation"]["verdict"] == "real" or content["observation"]["verdict"] == "REAL"
    assert content["identity"]["degraded"] is True
    assert content["fingerprint"] and "package_published" in events
    assert content["review"]["review_required"] is True
    assert content["review"]["decision_state"] == "awaiting_review"
    assert content["diagnosis"]["failure_class"] == "schema_contract"
    recommendation = content["recommendation"]
    assert recommendation["status"] == "proposed_not_applied" and recommendation["advice_grade"] == "High"
    assert recommendation["response_type"] == "code_change" and recommendation["target"]["line"] == 16
    assert recommendation["before_after"] == (
        "before: src.net_cents as net_cents\nafter: src.net_amount_minor as net_cents"
    )
    assert all(v.startswith("Proposed check") for v in recommendation["validation"])


async def test_every_variant_publishes_a_package(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    expected = {
        "a1_no_contract": "schema_contract",
        "a3_refresh_failed": "data_pipeline",
        "a4_late_source": "api_dependency",
        "a5_injection": "schema_contract",
    }
    for name, failure_class in expected.items():
        content, _ = await run_case(tmp_path / name, name, migrator_engine, gateway_db, worker_db)
        assert content["diagnosis"]["failure_class"] == failure_class
        assert content["observation"]["severity"]["level"] == "S2"


async def test_package_is_deterministic_apart_from_timestamps(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    first, _ = await run_case(tmp_path / "a", "golden", migrator_engine, gateway_db, worker_db)
    second, _ = await run_case(tmp_path / "b", "golden", migrator_engine, gateway_db, worker_db)
    assert first["diagnosis"]["cause_grade"] == second["diagnosis"]["cause_grade"]
    assert [c["statement"] for c in first["diagnosis"]["claims"]] == [
        c["statement"] for c in second["diagnosis"]["claims"]
    ]
    assert first["identity"]["input_fingerprint"] != ""


@pytest.mark.parametrize("name", ["a1_no_contract", "golden"])
async def test_unverified_semantics_withhold_the_mapping(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine, name: str
) -> None:
    content, _ = await run_case(tmp_path, name, migrator_engine, gateway_db, worker_db)
    assert content["diagnosis"]["cause_grade"] == "High"
    recommendation = content["recommendation"]
    assert (
        recommendation["status"] == "withheld_pending_evidence" and recommendation["advice_grade"] == "Medium"
    )
    assert recommendation["before_after"] is None and recommendation["proposed_change"] is None
    assert "net_cents" in recommendation["withheld_reason"]


async def test_milestone_one_writes_only_the_phase_note(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    settings = make_settings(tmp_path, milestone=1)
    content, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, settings=settings)
    assert content["recommendation"]["status"] == "none"
    assert content["recommendation"]["phase_note"] == "Remediation is outside the first-evaluation scope."
    assert content["identity"]["milestone"] == 1


async def test_crashed_run_resumes_from_the_last_completed_stage(
    tmp_path: Path,
    migrator_engine: Engine,
    gateway_db: Engine,
    worker_db: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = make_case(tmp_path, "golden", migrator_engine, gateway_db)
    ctx = make_context(case, worker_db)
    with worker_db.begin() as connection:
        row = connection.execute(
            text("select data_cutoff, deadline from runs where run_id = :r"), {"r": case.run_id}
        ).one()
    fresh = ClaimedRun(case.run_id, case.incident_id, row[0], row[1], "tok", None, {}, {}, None, None, False)
    real_commit = main.commit_stage

    def crash_after_investigate(engine: Engine, run: ClaimedRun, stage: str, *args: object) -> None:
        real_commit(engine, run, stage, *args)
        if stage == "investigate":
            raise RuntimeError("worker killed")

    monkeypatch.setattr(main, "commit_stage", crash_after_investigate)
    with pytest.raises(RuntimeError):
        await execute(ctx.settings, worker_db, ctx.gateway, make_deps(), fresh)
    monkeypatch.setattr(main, "commit_stage", real_commit)
    with migrator_engine.connect() as connection:
        saved = connection.execute(
            text("select last_complete_stage, state, budget_state from runs where run_id = :r"),
            {"r": case.run_id},
        ).one()
        packages = connection.execute(
            text("select count(*) from packages where incident_id = :i"), {"i": case.incident_id}
        ).scalar_one()
    assert saved[0] == "investigate" and packages == 0
    resumed = ClaimedRun(
        case.run_id, case.incident_id, row[0], row[1], "tok", saved[0], saved[1], saved[2], None, None, True
    )
    await execute(ctx.settings, worker_db, ctx.gateway, make_deps(), resumed)
    with migrator_engine.connect() as connection:
        stages = (
            connection.execute(
                text(
                    "select stage from run_events where run_id = :r and type = 'stage_started' order by seq"
                ),
                {"r": case.run_id},
            )
            .scalars()
            .all()
        )
        grade = connection.execute(
            text("select content->'diagnosis'->>'cause_grade' from packages where incident_id = :i"),
            {"i": case.incident_id},
        ).scalar_one()
    assert grade == "High" and stages.count("observe") == 1


async def test_recovered_verdict_is_diagnosed_exactly_like_real(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    real, _ = await run_case(tmp_path / "real", "golden", migrator_engine, gateway_db, worker_db)
    recovered, _ = await run_case(
        tmp_path / "recovered", "a6_self_healed", migrator_engine, gateway_db, worker_db
    )
    assert recovered["observation"]["verdict"].upper() == "RECOVERED"
    assert recovered["observation"]["recovery_status"] == "recovered"
    diagnosis = recovered["diagnosis"]
    assert diagnosis["cause_grade"] == "High" == real["diagnosis"]["cause_grade"]
    assert diagnosis["failure_class"] == real["diagnosis"]["failure_class"]
    assert diagnosis["claims"] and len(diagnosis["claims"]) == len(real["diagnosis"]["claims"])
    assert [(i["asset"], i["status"]) for i in recovered["investigation"]["impact"]] == [
        (i["asset"], i["status"]) for i in real["investigation"]["impact"]
    ]
    assert recovered["recommendation"]["status"] == real["recommendation"]["status"]
    assert recovered["recommendation"]["status"] == "withheld_pending_evidence"


async def test_complete_review_package_excludes_unrelated_alerts(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    from tracer.domain.package import ApprovalPackage
    from tracer.worker.stages.prepare import PackageRejected, check_citations

    content, _ = await run_case(tmp_path, "coincident", migrator_engine, gateway_db, worker_db)
    package = ApprovalPackage.model_validate(content)
    assert len(package.observation.alerts) == 2
    assert package.observation.severity.evidence_ids
    assert package.investigation.first_bad_run and package.investigation.last_good_run
    assert package.run_declaration.trace_reference == f"/api/v1/runs/{package.identity.run_id}/trace"
    package.recommendation.evidence_ids.append("E99999")
    with pytest.raises(PackageRejected):
        check_citations(package)


async def test_gateway_error_is_a_gap_not_an_empty_success() -> None:
    import httpx

    from tracer.domain.evidence import GatewayRequest
    from tracer.worker.gateway_client import HttpGatewayClient

    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    client = HttpGatewayClient(Settings(), transport)
    response = await client.read(
        GatewayRequest(
            incident_id="i", run_id="r", attempt_id="a", capability="logs.query", resource_handle="h"
        )
    )
    assert response.source_status.outcome.value == "unavailable"
    assert not response.records and response.cost.attempts == 1
    await client.close()


async def test_a_gateway_that_is_still_starting_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from tracer.worker import gateway_client

    calls: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(403)

    monkeypatch.setattr(gateway_client, "RETRY_S", 0.01)
    client = gateway_client.HttpGatewayClient(Settings(), httpx.MockTransport(answer))
    with pytest.raises(gateway_client.GatewayRefused, match="refused"):
        await client.open("run_x")
    assert len(calls) == 3, "two refused connections are retried; an answer that says no is final"
    client.wait_s = 0
    calls.clear()
    with pytest.raises(gateway_client.GatewayRefused, match="could not be reached"):
        await client.open("run_x")
    assert len(calls) == 1
    await client.close()
