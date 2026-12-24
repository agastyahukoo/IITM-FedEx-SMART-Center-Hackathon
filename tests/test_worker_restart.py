from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

import tracer.worker.main as worker
import tracer.worker.stages.prepare as publishing
from eval.inprocess import InProcessGateway
from tests.test_investigate import make_deps
from tests.test_live_collection import ALERT, PROJECT, live_settings, platform, send
from tracer.common.settings import Settings
from tracer.common.timeutil import utcnow
from tracer.db.queue import claim_run
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.service import GatewayService

__all__ = ["platform"]


class Killed(BaseException):
    """The process is gone: nothing after this point runs, not even the handling of errors."""


async def take(settings: Settings, worker_db: Engine, gateway_db: Engine) -> str:
    run = claim_run(worker_db)
    assert run is not None
    gateway = InProcessGateway(GatewayService(settings, gateway_db, aliases=MemoryAliasStore()))
    await worker.process(settings, worker_db, gateway, make_deps(None), run)
    return run.run_id


def lease_runs_out(migrator: Engine, run_id: str) -> None:
    with migrator.begin() as connection:
        connection.execute(
            text("update runs set lease_expires_at = now() - interval '1 minute' where run_id = :r"),
            {"r": run_id},
        )


def outcome(migrator: Engine, run_id: str) -> tuple[Any, ...]:
    with migrator.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "select r.status, i.status, (select count(*) from packages p where p.incident_id = i.incident_id),"
                    " (select count(*) from run_events e where e.run_id = r.run_id and e.type = 'package_published')"
                    " from runs r join incidents i using (incident_id) where r.run_id = :r"
                ),
                {"r": run_id},
            ).one()
        )


@pytest.mark.parametrize(
    "moment", ["before the run is closed", "before the last stage is recorded", "before the trace says so"]
)
async def test_a_published_run_is_closed_after_the_worker_died(
    moment: str,
    tmp_path: Path,
    platform: Path,
    api_db: Engine,
    worker_db: Engine,
    gateway_db: Engine,
    migrator_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = live_settings(tmp_path, {PROJECT: platform})
    event = {**ALERT, "source_event_id": f"evt-restart-{utcnow().timestamp()}"}
    run_id = send(settings, api_db, migrator_engine, event)
    keep = worker.commit_stage

    def die(*_: object) -> None:
        raise Killed

    def die_at_prepare(engine: Engine, run: Any, stage: str, *rest: Any) -> None:
        if stage == "prepare":
            raise Killed
        keep(engine, run, stage, *rest)

    with monkeypatch.context() as patch:
        if moment == "before the run is closed":
            patch.setattr(worker, "finish", die)
        elif moment == "before the trace says so":
            patch.setattr(publishing, "announce", die)
        else:
            patch.setattr(worker, "commit_stage", die_at_prepare)
        with pytest.raises(Killed):
            await take(settings, worker_db, gateway_db)
    told = 0 if moment == "before the trace says so" else 1
    assert outcome(migrator_engine, run_id) == ("running", "investigating", 1, told)

    lease_runs_out(migrator_engine, run_id)
    assert await take(settings, worker_db, gateway_db) == run_id
    assert outcome(migrator_engine, run_id) == ("completed", "awaiting_review", 1, 1)


async def test_a_run_that_nobody_interrupted_ends_the_same_way(
    tmp_path: Path,
    platform: Path,
    api_db: Engine,
    worker_db: Engine,
    gateway_db: Engine,
    migrator_engine: Engine,
) -> None:
    settings = live_settings(tmp_path, {PROJECT: platform})
    event = {**ALERT, "source_event_id": f"evt-whole-{utcnow().timestamp()}"}
    run_id = send(settings, api_db, migrator_engine, event)
    assert await take(settings, worker_db, gateway_db) == run_id
    assert outcome(migrator_engine, run_id) == ("completed", "awaiting_review", 1, 1)


async def test_a_worker_that_lost_the_run_cannot_close_it(
    tmp_path: Path, platform: Path, api_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    settings = live_settings(tmp_path, {PROJECT: platform})
    event = {**ALERT, "source_event_id": f"evt-lost-{utcnow().timestamp()}"}
    run_id = send(settings, api_db, migrator_engine, event)
    slow = claim_run(worker_db)
    assert slow is not None and slow.run_id == run_id
    lease_runs_out(migrator_engine, run_id)
    second = claim_run(worker_db)
    assert second is not None and second.run_id == run_id
    worker.finish(worker_db, slow, "failed")
    assert outcome(migrator_engine, run_id)[:2] == ("running", "investigating")
    worker.finish(worker_db, second, "completed")
    assert outcome(migrator_engine, run_id)[:2] == ("completed", "awaiting_review")
