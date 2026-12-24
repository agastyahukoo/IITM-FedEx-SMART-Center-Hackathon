import asyncio
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request

from tracer.common.logging import configure_logging, get_logger
from tracer.common.settings import Settings, get_settings
from tracer.db.engine import gateway_engine
from tracer.domain.evidence import GatewayResponse
from tracer.gateway.models import OpenResponse
from tracer.gateway.scope import PolicyDenied
from tracer.gateway.service import GatewayService

log = get_logger("gateway")


def create_app(settings: Settings, service: GatewayService | None = None) -> FastAPI:
    gateway = service or GatewayService(settings, gateway_engine(settings))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        gateway.register_bundles()
        gateway.register_projects()

        async def rescan() -> None:
            while True:
                await asyncio.sleep(settings.bundles.rescan_s)
                await asyncio.to_thread(gateway.register_bundles)
                await asyncio.to_thread(gateway.register_projects)

        async def monitor() -> None:
            while True:
                try:
                    await asyncio.to_thread(gateway.watch)
                except Exception as error:
                    log.warning("monitor_check_failed", reason=type(error).__name__)
                await asyncio.sleep(settings.monitor.interval_s)

        tasks = [asyncio.create_task(rescan())]
        if settings.monitor.interval_s > 0:
            tasks.append(asyncio.create_task(monitor()))
        yield
        for task in tasks:
            task.cancel()

    app = FastAPI(title="tracer-gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def authorise(authorization: Annotated[str | None, Header()] = None) -> None:
        expected = f"Bearer {settings.gateway_token.get_secret_value()}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorised")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/runs/{run_id}/open", dependencies=[Depends(authorise)])
    async def open_run(run_id: str) -> OpenResponse:
        try:
            return gateway.open_run(run_id)
        except PolicyDenied as error:
            raise HTTPException(status_code=403, detail=error.reason) from error

    @app.post("/v1/read", dependencies=[Depends(authorise)])
    async def read(request: Request) -> GatewayResponse:
        body: Any = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="object expected")
        return await gateway.read(body)

    return app


def run() -> None:
    settings = get_settings()
    configure_logging()
    uvicorn.run(create_app(settings), host=settings.gateway.listen, port=8081)
