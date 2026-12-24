import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine

from tracer.api.deps import LoginLimiter, bootstrap
from tracer.api.intake import raise_findings
from tracer.api.routes_auth import router as auth_router
from tracer.api.routes_core import router as core_router
from tracer.api.routes_models import router as models_router
from tracer.api.routes_packages import router as package_router
from tracer.common.logging import configure_logging, get_logger
from tracer.common.settings import Settings, get_settings
from tracer.db.engine import api_engine

INTAKE_S = 2.0
log = get_logger("api")
HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';"
    " img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self';"
    " frame-ancestors 'none'",
}


def create_app(
    settings: Settings, engine: Engine | None = None, models_transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    database = engine or api_engine(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async def intake() -> None:
            while True:
                try:
                    await asyncio.to_thread(raise_findings, database, settings)
                except Exception as error:
                    log.warning("monitor_intake_failed", reason=type(error).__name__)
                await asyncio.sleep(INTAKE_S)

        task = asyncio.create_task(intake())
        yield
        task.cancel()

    app = FastAPI(title="tracer-api", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = database
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(core_router, prefix="/api/v1")
    app.include_router(package_router, prefix="/api/v1")
    app.include_router(models_router, prefix="/api/v1")
    app.state.models_http = httpx.AsyncClient(
        base_url=settings.manager.url,
        transport=models_transport,
        headers={"x-tracer-internal": settings.internal_token.get_secret_value()},
    )
    app.state.default_accounts = bootstrap(app.state.engine, settings)
    app.state.limiter = LoginLimiter(settings.auth)

    @app.middleware("http")
    async def protect(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(Exception)
    async def unhandled(_: object, error: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": "internal error"})

    ui = Path(settings.ui_dir)
    if ui.is_dir():
        assets = ui / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            candidate = (ui / path).resolve()
            if path and ui.resolve() in candidate.parents and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(ui / "index.html")

    return app


def run() -> None:
    configure_logging()
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.auth.listen, port=8080)
