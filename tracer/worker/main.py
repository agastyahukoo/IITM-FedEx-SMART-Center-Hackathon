import asyncio
import contextlib
import json
import logging
import signal
import time
from collections.abc import Awaitable, Callable

import structlog
from sqlalchemy import Engine, text
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError

from tracer.common.logging import configure_logging
from tracer.common.production import require_ready
from tracer.common.settings import Settings, get_settings
from tracer.common.timeutil import utcnow
from tracer.common.transport import client_tls
from tracer.db.access import as_run, gateway_scope
from tracer.db.engine import worker_engine
from tracer.db.queue import (
    LEASE_SECONDS,
    ClaimedRun,
    LeaseLost,
    close_run,
    commit_stage,
    release_run,
    renew_lease,
)
from tracer.domain.cases import BudgetState
from tracer.model.client import (
    DisabledModelClient,
    ModelClient,
    ModelDigestMismatch,
    ModelUnavailable,
    OllamaClient,
)
from tracer.model.prompts import PromptLibrary
from tracer.playbooks.registry import PlaybookRegistry
from tracer.worker.book import EvidenceBook, reads_of
from tracer.worker.budget import BudgetManager
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.gateway_client import GatewayClient, HttpGatewayClient
from tracer.worker.graph import GraphState, build_graph
from tracer.worker.notices import leave_notices
from tracer.worker.privacy import fault
from tracer.worker.profiles import ModelRouter
from tracer.worker.slots import Slots
from tracer.worker.state import WorkflowState
from tracer.worker.trace import TraceWriter

STARTUP_FIRST_DELAY_S = 2.0
STARTUP_MAX_DELAY_S = 30.0
HEARTBEAT_S = 30
log = structlog.get_logger()


def restore_state(run: ClaimedRun, incident_environment: str) -> WorkflowState:
    if run.state:
        return WorkflowState.model_validate(run.state)
    return WorkflowState(
        incident_id=run.incident_id,
        run_id=run.run_id,
        data_cutoff=run.data_cutoff,
        deadline=run.deadline,
        environment=incident_environment,
        follow_up_question=run.follow_up_question,
    )


def make_context(settings: Settings, engine: Engine, gateway: GatewayClient, run: ClaimedRun) -> RunContext:
    remaining = max(1.0, (run.deadline - utcnow()).total_seconds())
    budget = BudgetManager.start(settings.budget, remaining)
    budget.inactive = {"adviser"} if settings.milestone == 1 else set()
    if settings.model.use == "focused":
        budget.inactive |= {"diagnostician", "adviser", "narrator"}
    budget.state = BudgetState.model_validate(run.budget_state) if run.budget_state else BudgetState()
    book = EvidenceBook()
    book.load(engine, run.incident_id, run.run_id)
    return RunContext(
        settings,
        engine,
        gateway,
        budget,
        TraceWriter(engine, run.run_id, run.lease_token),
        book,
        run.incident_id,
        run.run_id,
        run.data_cutoff,
        reads_of(engine, run.run_id),
    )


async def heartbeat(
    engine: Engine, run: ClaimedRun, work: asyncio.Task[None], lease_s: int = LEASE_SECONDS
) -> None:
    pause = min(HEARTBEAT_S, lease_s / 3)
    renewed = time.monotonic()
    while not work.done():
        await asyncio.sleep(pause)
        try:
            await asyncio.to_thread(renew_lease, engine, run.run_id, run.lease_token, lease_s)
            renewed = time.monotonic()
        except LeaseLost:
            work.cancel()
            return
        except SQLAlchemyError as error:
            log.warning("lease not renewed", run_id=run.run_id, error=type(error).__name__)
            if time.monotonic() - renewed > lease_s - pause:
                work.cancel()
                return


async def execute(
    settings: Settings, engine: Engine, gateway: GatewayClient, deps: Deps, run: ClaimedRun
) -> None:
    with gateway_scope(run.run_id, run.lease_token):
        await execute_scoped(settings, as_run(engine, run.run_id, run.lease_token), gateway, deps, run)


async def execute_scoped(
    settings: Settings, engine: Engine, gateway: GatewayClient, deps: Deps, run: ClaimedRun
) -> None:
    with engine.connect() as connection:
        environment = connection.execute(
            text("select environment from incidents where incident_id = :i"), {"i": run.incident_id}
        ).scalar_one()
    state = restore_state(run, environment)
    if state.next_stage == "done":
        return
    ctx = make_context(settings, engine, gateway, run)
    for view in state.handles:
        ctx.book.add_handle(view)

    def commit(stage: str, current: WorkflowState) -> None:
        patch = {"stage": stage if current.next_stage != "done" else "done"}
        if current.severity:
            patch["severity"] = current.severity["level"]
        if current.failure_class_final:
            patch["failure_class"] = current.failure_class_final
        with engine.begin() as connection:
            connection.execute(
                text("update incidents set summary = summary || cast(:p as jsonb) where incident_id = :i"),
                {"p": json.dumps(patch), "i": run.incident_id},
            )
        commit_stage(
            engine,
            run,
            stage,
            json.loads(current.model_dump_json()),
            ctx.budget.state.model_dump(mode="json"),
            {"detail": {"next": current.next_stage, "degraded": current.degraded}},
        )

    graph = build_graph(ctx, deps, commit)
    await graph.ainvoke(GraphState(state))


def set_aside(engine: Engine, run: ClaimedRun, counted: bool) -> None:
    try:
        freed = release_run(engine, run.run_id, run.lease_token, counted)
    except SQLAlchemyError as error:
        log.warning("run waits for its lease to end", run_id=run.run_id, error=type(error).__name__)
        return
    if freed:
        log.info("run returned to the queue", run_id=run.run_id, stage=run.last_complete_stage)


def finish(engine: Engine, run: ClaimedRun, status: str) -> None:
    incident_status = "awaiting_review" if status == "completed" else "failed"
    close_run(engine, run.run_id, run.lease_token, status, incident_status)


async def process(
    settings: Settings, engine: Engine, gateway: GatewayClient, deps: Deps, run: ClaimedRun
) -> None:
    work = asyncio.create_task(execute(settings, engine, gateway, deps, run))
    beat = asyncio.create_task(heartbeat(engine, run, work, settings.worker.lease_s))
    try:
        await work
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is None or not current.cancelling():
            log.warning("lease lost, abandoning run", run_id=run.run_id)
            return
        set_aside(engine, run, counted=False)
        raise
    except LeaseLost:
        log.warning("lease lost, abandoning run", run_id=run.run_id)
        return
    except (OperationalError, InterfaceError) as error:
        log.warning(
            "database connection lost, run will resume", run_id=run.run_id, error=type(error).__name__
        )
        set_aside(engine, run, counted=True)
        return
    except Exception as error:
        log.error("run failed", run_id=run.run_id, **fault(error))
        finish(engine, run, "failed")
        return
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
    leave_notices(engine, run.run_id, run.lease_token)
    finish(engine, run, "completed")


async def verify_startup(
    model: ModelClient, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, limit_s: float = 180.0
) -> None:
    if not isinstance(model, OllamaClient):
        return
    delay, waited = STARTUP_FIRST_DELAY_S, 0.0
    while True:
        try:
            info = await model.verify()
        except ModelUnavailable as error:
            if waited >= limit_s:
                log.error(
                    "model unavailable after the startup limit; runs continue and each model call that"
                    " fails is counted and marks the package degraded",
                    reason=str(error),
                    waited_s=waited,
                )
                return
            log.warning("model service not ready, retrying", reason=str(error), retry_in_s=delay)
            await sleep(delay)
            waited += delay
            delay = min(delay * 2, STARTUP_MAX_DELAY_S)
            continue
        except ModelDigestMismatch as error:
            log.error("model digest mismatch, refusing to start", reason=str(error))
            raise
        log.info("model verified", name=info.name, digest=info.digest)
        return


async def serve(settings: Settings) -> None:
    engine = worker_engine(settings)
    registry = PlaybookRegistry.load(settings.playbooks_dir)
    model_slots = asyncio.Semaphore(settings.model.in_flight)
    configured = settings.model.enabled and bool(settings.model.digest)
    model: ModelClient = (
        OllamaClient(settings.model, verify=client_tls(settings), slots=model_slots)
        if configured
        else DisabledModelClient()
    )
    await verify_startup(model, limit_s=settings.model.startup_wait_s)
    deps = Deps(registry, model, PromptLibrary(settings.prompts_dir))
    router = ModelRouter(settings, engine, slots=model_slots)
    gateway = HttpGatewayClient(settings)

    async def investigate(run: ClaimedRun) -> None:
        with gateway_scope(run.run_id, run.lease_token):
            selected = await router.deps_for(deps, run.run_id)
        await process(settings, engine, gateway, selected, run)

    slots = Slots(settings.worker, engine, investigate)
    loop = asyncio.get_running_loop()
    for name in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(name, slots.stop)
        except NotImplementedError:
            signal.signal(name, lambda *_: loop.call_soon_threadsafe(slots.stop))
    log.info("worker started", playbooks=len(registry.playbooks), slots=settings.worker.slots)
    await slots.serve()
    await gateway.close()
    log.info("worker stopped", finished=slots.finished)


def run() -> None:
    settings = get_settings()
    configure_logging(settings)
    require_ready(settings, "worker")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(serve(settings))
