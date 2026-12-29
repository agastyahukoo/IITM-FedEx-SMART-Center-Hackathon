import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, OperationalError

from tests.conftest import url_for
from tracer.common.ids import new_incident_id, new_run_id
from tracer.common.settings import ModelConfig, Settings, WorkerConfig
from tracer.db.queue import (
    ClaimedRun,
    LeaseLost,
    claim_run,
    close_run,
    commit_stage,
    release_run,
    renew_lease,
)
from tracer.model.client import ModelTimeout, OllamaClient
from tracer.worker import main as worker
from tracer.worker.slots import Slots


@pytest.fixture(autouse=True)
def empty_queue(migrator_engine: Engine) -> None:
    with migrator_engine.begin() as connection:
        connection.execute(text("update runs set status = 'completed' where status in ('queued', 'running')"))
        connection.execute(text("update runs set claimed_at = null"))


def queue(migrator: Engine, project: str, age_s: int = 0, wall_clock_s: int | None = 900) -> str:
    incident, run = new_incident_id(), new_run_id()
    with migrator.begin() as connection:
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope) values (:i, 'production', :p)"
            ),
            {"i": incident, "p": project},
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, deadline, accepted_at, created_at, wall_clock_s,"
                " status) values (:r, :i, now(), now() + interval '15 minutes', now() - make_interval(secs => :a),"
                " now() - make_interval(secs => :a), :w, 'queued')"
            ),
            {"r": run, "i": incident, "a": age_s, "w": wall_clock_s},
        )
    return run


def row(engine: Engine, run_id: str, *columns: str) -> tuple[Any, ...]:
    with engine.connect() as connection:
        found = connection.execute(
            text(
                f"select {', '.join(columns)} from runs r join incidents i using (incident_id) where run_id = :r"
            ),
            {"r": run_id},
        ).one()
        return tuple(found)


def expire(engine: Engine, run_id: str, seconds: int = 1) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("update runs set lease_expires_at = now() - make_interval(secs => :s) where run_id = :r"),
            {"r": run_id, "s": seconds},
        )


def claimed(engine: Engine, **limits: int) -> ClaimedRun:
    run = claim_run(engine, **limits)
    assert run is not None
    return run


def test_a_project_with_many_alerts_does_not_starve_another(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    busy = [queue(migrator_engine, "busy", age_s=100 - n) for n in range(5)]
    quiet = queue(migrator_engine, "quiet", age_s=1)
    order = [claimed(worker_db, per_project=2).run_id for _ in range(3)]
    assert order == [busy[0], quiet, busy[1]]
    assert claim_run(worker_db, per_project=2) is None
    late = queue(migrator_engine, "late")
    assert claimed(worker_db, per_project=2).run_id == late


def test_projects_take_turns_when_one_worker_serves_them(migrator_engine: Engine, worker_db: Engine) -> None:
    first = [queue(migrator_engine, "first", age_s=60 - n) for n in range(3)]
    second = [queue(migrator_engine, "second", age_s=30 - n) for n in range(3)]
    order = []
    for _ in range(6):
        run = claimed(worker_db, per_project=1)
        order.append(run.run_id)
        close_run(worker_db, run.run_id, run.lease_token, "completed", "awaiting_review")
    assert order == [first[0], second[0], first[1], second[1], first[2], second[2]]


def test_competing_workers_never_share_a_run_or_pass_the_project_limit(migrator_engine: Engine) -> None:
    runs = {queue(migrator_engine, f"p{n % 4}") for n in range(20)}
    engines = [create_engine(url_for("app_worker")) for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda n: claim_run(engines[n % 8], per_project=2), range(24)))
    taken = [run.run_id for run in found if run]
    assert len(taken) == len(set(taken)) == 8 and set(taken) < runs
    for engine in engines:
        engine.dispose()


def test_waiting_in_the_queue_does_not_use_the_time_of_the_investigation(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    run_id = queue(migrator_engine, "p", age_s=600, wall_clock_s=300)
    run = claimed(worker_db)
    waited, allowed = row(
        migrator_engine,
        run_id,
        "extract(epoch from started_at - accepted_at)",
        "extract(epoch from deadline - started_at)",
    )
    assert waited == pytest.approx(600, abs=5) and allowed == pytest.approx(300, abs=1)
    close_run(worker_db, run_id, run.lease_token, "completed", "awaiting_review")
    assert row(migrator_engine, run_id, "finished_at >= started_at", "claims") == (True, 1)


def test_an_outage_does_not_use_the_time_of_the_investigation(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    run_id = queue(migrator_engine, "p", wall_clock_s=300)
    first = claimed(worker_db)
    expire(migrator_engine, run_id, 3600)
    second = claimed(worker_db)
    assert (second.deadline - first.deadline).total_seconds() == pytest.approx(3600, abs=5)
    assert row(migrator_engine, run_id, "claims", "started_at < claimed_at") == (2, True)


def test_a_run_that_keeps_stopping_its_worker_is_failed_and_says_why(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    poison = queue(migrator_engine, "p", age_s=50)
    for _ in range(3):
        assert claimed(worker_db, most_claims=3).run_id == poison
        expire(migrator_engine, poison)
    healthy = queue(migrator_engine, "p")
    assert claimed(worker_db, most_claims=3).run_id == healthy
    assert row(migrator_engine, poison, "r.status", "i.status", "lease_token") == ("failed", "failed", None)
    with migrator_engine.connect() as connection:
        told = connection.execute(
            text("select type, payload->'detail'->>'reason' from run_events where run_id = :r"), {"r": poison}
        ).one()
    assert tuple(told) == ("run_stopped", "interrupted 3 times without finishing")


def test_a_released_run_keeps_its_checkpoint_and_costs_no_attempt(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    run_id = queue(migrator_engine, "p")
    run = claimed(worker_db)
    commit_stage(worker_db, run, "observe", {"next_stage": "investigate"}, {"source_attempts_used": 7}, {})
    assert release_run(worker_db, run_id, run.lease_token, counted=False)
    assert row(migrator_engine, run_id, "r.status", "i.status", "claims") == ("queued", "queued", 0)
    with pytest.raises(LeaseLost):
        renew_lease(worker_db, run_id, run.lease_token)
    assert not release_run(worker_db, run_id, run.lease_token, counted=False)
    again = claimed(worker_db)
    assert again.resumed and again.state == {"next_stage": "investigate"}
    assert again.budget_state == {"source_attempts_used": 7}


def test_only_the_worker_can_claim_and_the_limits_are_checked(gateway_db: Engine, worker_db: Engine) -> None:
    for engine, limits in (
        (gateway_db, {}),
        (worker_db, {"per_project": 0}),
        (worker_db, {"most_claims": 0}),
    ):
        with pytest.raises(DBAPIError):
            claim_run(engine, **limits)


async def until(condition: Any, limit_s: float = 10) -> None:
    end = time.monotonic() + limit_s
    while not condition():
        assert time.monotonic() < end, "the expected state was not reached"
        await asyncio.sleep(0.02)


async def test_slots_bound_the_investigations_and_finish_them_on_stop(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    runs = [queue(migrator_engine, f"p{n}") for n in range(6)]
    active: set[str] = set()
    most, done = 0, []
    gate = asyncio.Event()

    async def work(run: ClaimedRun) -> None:
        nonlocal most
        active.add(run.run_id)
        most = max(most, len(active))
        await gate.wait()
        active.discard(run.run_id)
        close_run(worker_db, run.run_id, run.lease_token, "completed", "awaiting_review")
        done.append(run.run_id)

    slots = Slots(WorkerConfig(slots=3, poll_s=0.02, drain_s=5), worker_db, work)
    serving = asyncio.create_task(slots.serve())
    await until(lambda: len(active) == 3)
    await asyncio.sleep(0.1)
    assert most == 3
    slots.stop()
    await asyncio.sleep(0.05)
    gate.set()
    await serving
    assert most == 3 and sorted(done) == sorted(runs[:3])
    assert {row(migrator_engine, r, "r.status")[0] for r in runs[3:]} == {"queued"}


async def test_an_investigation_that_outlasts_the_stop_goes_back_to_the_queue(
    migrator_engine: Engine, worker_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = queue(migrator_engine, "p")
    started = asyncio.Event()

    async def endless(*_: Any) -> None:
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(worker, "execute", endless)

    async def work(run: ClaimedRun) -> None:
        await worker.process(Settings(), worker_db, None, None, run)  # type: ignore[arg-type]

    slots = Slots(WorkerConfig(poll_s=0.02, drain_s=0.05), worker_db, work)
    serving = asyncio.create_task(slots.serve())
    await started.wait()
    slots.stop()
    await serving
    assert row(migrator_engine, run_id, "r.status", "i.status", "claims") == ("queued", "queued", 0)


async def test_a_database_interruption_neither_stops_the_worker_nor_loses_the_run(
    migrator_engine: Engine, worker_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = queue(migrator_engine, "p")
    calls = 0

    async def interrupted(*_: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("select 1", {}, Exception("server closed the connection"))

    monkeypatch.setattr(worker, "execute", interrupted)
    monkeypatch.setattr("tracer.worker.slots.DATABASE_RETRY_S", 0.02)
    refused = 0

    def claim(engine: Engine, ttl: int, **limits: int) -> ClaimedRun | None:
        nonlocal refused
        if refused < 3:
            refused += 1
            raise OperationalError("select 1", {}, Exception("connection refused"))
        return claim_run(engine, ttl, **limits)

    monkeypatch.setattr("tracer.worker.slots.claim_run", claim)

    async def work(run: ClaimedRun) -> None:
        await worker.process(Settings(), worker_db, None, None, run)  # type: ignore[arg-type]

    slots = Slots(WorkerConfig(poll_s=0.02), worker_db, work)
    serving = asyncio.create_task(slots.serve())
    await until(lambda: row(migrator_engine, run_id, "r.status")[0] == "completed")
    slots.stop()
    await serving
    assert (refused, calls) == (3, 2)
    assert row(migrator_engine, run_id, "claims", "i.status") == (2, "awaiting_review")


async def test_model_calls_are_limited_apart_from_the_investigations() -> None:
    lock = threading.Lock()
    active = most = 0

    async def answer(_: httpx.Request) -> httpx.Response:
        nonlocal active, most
        with lock:
            active += 1
            most = max(most, active)
        await asyncio.sleep(0.1)
        with lock:
            active -= 1
        return httpx.Response(
            200, json={"message": {"content": "{}"}, "prompt_eval_count": 1, "eval_count": 1}
        )

    client = OllamaClient(ModelConfig(in_flight=2), httpx.MockTransport(answer))
    results = await asyncio.gather(*(client.complete("s", "u", {}, 10, 30) for _ in range(6)))
    assert most == 2
    assert max(r.waited for r in results) >= 0.15 and max(r.seconds for r in results) < 0.3
    busy = asyncio.gather(*(client.complete("s", "u", {}, 10, 30) for _ in range(40)))
    await asyncio.sleep(0.01)
    with pytest.raises(ModelTimeout, match="no free model slot"):
        await client.complete("s", "u", {}, 10, 1)
    await busy
