import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import structlog
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from tracer.common.settings import WorkerConfig
from tracer.db.health import REPORT_S, instance_name, memory_mb, report_health
from tracer.db.queue import ClaimedRun, claim_run

DATABASE_RETRY_S = 1.0
DATABASE_RETRY_MAX_S = 30.0
log = structlog.get_logger()


def show_alive(path: Path | None) -> None:
    if path is not None:
        path.touch()


class Slots:
    def __init__(
        self, config: WorkerConfig, engine: Engine, work: Callable[[ClaimedRun], Awaitable[None]]
    ) -> None:
        self.config = config
        self.engine = engine
        self.work = work
        self.active: dict[asyncio.Task[None], str] = {}
        self.stopping = asyncio.Event()
        self.reported = 0.0
        self.finished = 0
        self.crashed = 0

    def stop(self) -> None:
        self.stopping.set()

    async def pause(self, seconds: float) -> None:
        waiting: set[asyncio.Task[object]] = {asyncio.create_task(self.stopping.wait())}
        try:
            await asyncio.wait({*waiting, *self.active}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waiting:
                task.cancel()

    async def report(self) -> None:
        if time.monotonic() - self.reported < REPORT_S:
            return
        self.reported = time.monotonic()
        detail = {
            "slots": self.config.slots,
            "active": len(self.active),
            "finished": self.finished,
            "crashed": self.crashed,
            "memory_mb": memory_mb(),
        }
        await asyncio.to_thread(report_health, self.engine, instance_name(), detail)

    def collect(self) -> None:
        for task in [t for t in self.active if t.done()]:
            run_id = self.active.pop(task)
            self.finished += 1
            if not task.cancelled() and (error := task.exception()) is not None:
                self.crashed += 1
                log.error("run abandoned until its lease ends", run_id=run_id, error=type(error).__name__)

    async def serve(self) -> None:
        delay = DATABASE_RETRY_S
        while not self.stopping.is_set():
            self.collect()
            run = None
            try:
                await self.report()
                if len(self.active) < self.config.slots:
                    run = await asyncio.to_thread(
                        claim_run,
                        self.engine,
                        self.config.lease_s,
                        per_project=self.config.per_project,
                        most_claims=self.config.max_claims,
                    )
            except SQLAlchemyError as error:
                log.warning("database not available, retrying", error=type(error).__name__, retry_in_s=delay)
                await self.pause(delay)
                delay = min(delay * 2, DATABASE_RETRY_MAX_S)
                continue
            delay = DATABASE_RETRY_S
            show_alive(self.config.alive_file)
            if run is None:
                await self.pause(self.config.poll_s)
                continue
            self.active[asyncio.create_task(self.wrapped(run))] = run.run_id
        await self.drain()

    async def wrapped(self, run: ClaimedRun) -> None:
        await self.work(run)

    async def drain(self) -> None:
        if not self.active:
            return
        log.info("stopping: waiting for running investigations", active=len(self.active))
        _, unfinished = await asyncio.wait(self.active, timeout=self.config.drain_s)
        for task in unfinished:
            task.cancel()
        for task in unfinished:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.collect()
