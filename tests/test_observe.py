from pathlib import Path

from sqlalchemy import Engine, text

from tests.helpers import Case, make_case, make_context, make_state
from tracer.domain.base import Verdict
from tracer.worker.stages.observe import observe


async def run_observe(
    tmp_path: Path, name: str, migrator: Engine, gateway: Engine, worker: Engine, **kw: object
):
    case = make_case(tmp_path, name, migrator, gateway, **kw)
    ctx = make_context(case, worker)
    state = await observe(ctx, make_state(case))
    return case, ctx, state


async def test_stale_dashboard_and_failed_upstream_publish_group_together(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    case, ctx, state = await run_observe(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    assert state.verdict is Verdict.real
    assert state.alerting_asset == "zephyr-sales-dashboard" and state.alerting_criticality == "critical"
    assert (
        state.lateness["expected_batch"] == "2026-12-14T09:00:00Z"
        and state.lateness["minutes_past_deadline"] == 15
    )
    assert state.lateness["batches_behind"] == 1 and state.lateness["data_age_minutes"] == 60
    grouped = [a for a in state.alerts if a["grouped"]]
    assert {a["rule"] for a in grouped} == {"dashboard_freshness", "task_failed"}
    assert "dependency path" in next(a for a in grouped if a["rule"] == "task_failed")["grouping_reason"]
    assert state.locations["first_failing_component"] == "zephyr_stage_orders"
    assert state.locations["first_failing_time"] == "2026-12-14T09:02:05Z"
    assert state.next_stage == "investigate"
    assert any(d.kind == "lateness" for d in ctx.book.derivations.values())


async def test_coincident_unrelated_alert_stays_separate(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, _, state = await run_observe(tmp_path, "coincident", migrator_engine, gateway_db, worker_db)
    separate = [a for a in state.alerts if not a["grouped"]]
    assert [a["rule"] for a in separate] == ["latency_high"]
    assert "no shared verified run" in separate[0]["grouping_reason"]
    assert len([a for a in state.alerts if a["grouped"]]) == 2


async def test_refresh_failure_is_first_failing_component_and_publish_branch_stops(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, _, state = await run_observe(tmp_path, "a3_refresh_failed", migrator_engine, gateway_db, worker_db)
    assert state.verdict is Verdict.real
    assert state.locations["first_failing_component"] == "zephyr_refresh_dashboard"
    assert "zephyr_publish_orders" in state.healthy_nodes
    assert not any(
        e["from"] == "zephyr_stage_orders" and e["to"] == "zephyr_publish_orders" for e in state.edges
    )


async def test_late_source_names_stage_as_first_failure(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, _, state = await run_observe(tmp_path, "a4_late_source", migrator_engine, gateway_db, worker_db)
    assert state.locations["first_failing_component"] == "zephyr_stage_orders"


async def test_false_alarm_needs_positive_counterevidence(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    import json

    def timely(path: Path) -> None:
        file = path / "freshness.json"
        data = json.loads(file.read_text())
        data["samples"][0]["latest_published_batch"] = "2026-12-14T09:00:00Z"
        file.write_text(json.dumps(data))

    _, _, state = await run_observe(tmp_path, "golden", migrator_engine, gateway_db, worker_db, mutate=timely)
    assert state.verdict is Verdict.false_alarm and "timely publication" in state.verdict_reason
    assert state.next_stage == "recommend"


async def test_missing_policy_is_inconclusive_not_real(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    def drop_policy(path: Path) -> None:
        (path / "policy.json").unlink()

    _, _, state = await run_observe(
        tmp_path, "golden", migrator_engine, gateway_db, worker_db, mutate=drop_policy
    )
    assert state.verdict is Verdict.inconclusive
    assert state.next_stage == "investigate"


async def test_recovered_when_later_sample_shows_publication(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    import json

    def recover(path: Path) -> None:
        file = path / "freshness.json"
        data = json.loads(file.read_text())
        data["samples"].append(
            {
                "asset": "zephyr-sales-dashboard",
                "sampled_at": "2026-12-14T09:34:00Z",
                "latest_published_batch": "2026-12-14T09:00:00Z",
                "latest_published_at": "2026-12-14T09:33:00Z",
                "state": "fresh",
            }
        )
        file.write_text(json.dumps(data))

    _, _, state = await run_observe(
        tmp_path, "golden", migrator_engine, gateway_db, worker_db, mutate=recover
    )
    assert state.verdict is Verdict.recovered and state.recovery_status == "recovered"


async def test_source_budget_used_is_within_limits_and_trace_written(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    case, ctx, _ = await run_observe(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    assert ctx.budget.state.source_attempts_used <= 20
    with migrator_engine.connect() as connection:
        types = (
            connection.execute(
                text("select type from run_events where run_id = :r order by seq"), {"r": case.run_id}
            )
            .scalars()
            .all()
        )
    assert types[0] == "stage_started" and "read_completed" in types and types[-1] == "stage_completed"
    assert isinstance(case, Case)
