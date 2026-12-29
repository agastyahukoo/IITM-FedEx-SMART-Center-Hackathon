import asyncio
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from tracer.common.logging import configure_logging, get_logger
from tracer.common.production import require_ready
from tracer.common.settings import Settings, get_settings
from tracer.common.transport import serve
from tracer.db.access import gateway_scope
from tracer.db.engine import gateway_engine
from tracer.db.health import REPORT_S, instance_name, report_health
from tracer.domain.evidence import GatewayResponse
from tracer.gateway.collect import LEFTOVER_S, clear_leftovers
from tracer.gateway.models import OpenResponse
from tracer.gateway.sanitise.pii import analyzer
from tracer.gateway.scope import PolicyDenied
from tracer.gateway.service import GatewayService

log = get_logger("gateway")


def create_app(settings: Settings, service: GatewayService | None = None) -> FastAPI:
    require_ready(settings, "gateway")
    gateway = service or GatewayService(settings, gateway_engine(settings))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        clear_leftovers(settings.live, LEFTOVER_S)
        gateway.register_bundles()
        gateway.register_projects()

        async def rescan() -> None:
            while True:
                await asyncio.sleep(settings.bundles.rescan_s)
                try:
                    await asyncio.to_thread(gateway.register_bundles)
                    await asyncio.to_thread(gateway.register_projects)
                except SQLAlchemyError as error:
                    log.warning("source_scan_failed", reason=type(error).__name__)

        async def monitor() -> None:
            while True:
                try:
                    await asyncio.to_thread(gateway.watch)
                except Exception as error:
                    log.warning("monitor_check_failed", reason=type(error).__name__)
                await asyncio.sleep(settings.monitor.interval_s)

        async def report() -> None:
            while True:
                try:
                    await asyncio.to_thread(report_health, gateway.engine, instance_name(), gateway.load())
                except SQLAlchemyError as error:
                    log.warning("health_report_failed", reason=type(error).__name__)
                await asyncio.sleep(REPORT_S)

        tasks = [asyncio.create_task(rescan()), asyncio.create_task(report())]
        if settings.monitor.interval_s > 0:
            tasks.append(asyncio.create_task(monitor()))
        yield
        gateway.connectors.stop()
        for task in tasks:
            task.cancel()

    app = FastAPI(title="tracer-gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(OperationalError)
    async def database_lost(_: Request, error: OperationalError) -> JSONResponse:
        log.warning("database_not_available", reason=type(error.orig).__name__)
        return JSONResponse({"detail": "the database is not available"}, 503)

    def authorise(authorization: Annotated[str | None, Header()] = None) -> None:
        sent = (authorization or "").encode()
        held = [f"Bearer {token}".encode() for token in settings.accepted("gateway_token")]
        if not any([hmac.compare_digest(sent, expected) for expected in held]):
            raise HTTPException(status_code=401, detail="unauthorised")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        failed = await asyncio.to_thread(gateway.unready)
        return JSONResponse(
            {"status": "unready" if failed else "ready", "failed": failed}, 503 if failed else 200
        )

    @app.post("/v1/runs/{run_id}/open", dependencies=[Depends(authorise)])
    async def open_run(run_id: str, x_tracer_lease: Annotated[str | None, Header()] = None) -> OpenResponse:
        try:
            with gateway_scope(run_id, x_tracer_lease or ""):
                return await asyncio.to_thread(gateway.open_run, run_id)
        except PolicyDenied as error:
            raise HTTPException(status_code=403, detail=error.reason) from error

    @app.post("/v1/read", dependencies=[Depends(authorise)])
    async def read(
        request: Request, x_tracer_lease: Annotated[str | None, Header()] = None
    ) -> GatewayResponse:
        body: Any = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="object expected")
        with gateway_scope(str(body.get("run_id") or ""), x_tracer_lease or ""):
            return await gateway.read(body)

    @app.post("/v1/prepare", dependencies=[Depends(authorise)])
    async def prepare(
        request: Request, x_tracer_lease: Annotated[str | None, Header()] = None
    ) -> dict[str, int]:
        body: Any = await request.json()
        reads = body.get("reads") if isinstance(body, dict) else None
        if not isinstance(reads, list) or not all(isinstance(read, dict) for read in reads):
            raise HTTPException(status_code=400, detail="a list of reads is expected")
        run_id = str(reads[0].get("run_id") or "") if reads else ""
        with gateway_scope(run_id, x_tracer_lease or ""):
            return {"started": await gateway.prepare(reads)}

    return app


def run() -> None:
    settings = get_settings()
    configure_logging(settings)
    app = create_app(settings)
    analyzer()
    serve(app, settings, settings.gateway.listen, settings.gateway.port)
