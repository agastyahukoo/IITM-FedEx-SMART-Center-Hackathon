import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import httpx2
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine

from tracer.api.channels import load_channels
from tracer.api.deps import LoginLimiter, bootstrap
from tracer.api.intake import raise_findings
from tracer.api.mcp import router as mcp_router
from tracer.api.oidc import OidcClient
from tracer.api.questions import router as questions_router
from tracer.api.routes_auth import SSO_PATH
from tracer.api.routes_auth import router as auth_router
from tracer.api.routes_core import router as core_router
from tracer.api.routes_intake import router as intake_router
from tracer.api.routes_models import router as models_router
from tracer.api.routes_operations import router as operations_router
from tracer.api.routes_packages import router as package_router
from tracer.api.routes_scim import ScimProblem, problem_response
from tracer.api.routes_scim import router as scim_router
from tracer.api.tokens import router as tokens_router
from tracer.common.logging import configure_logging, get_logger
from tracer.common.production import require_ready
from tracer.common.settings import Settings, get_settings
from tracer.common.transport import client_tls, serve
from tracer.db.access import as_intake, intake_key
from tracer.db.engine import api_engine
from tracer.gateway.sanitise.pii import analyzer

INTAKE_S = 2.0
log = get_logger("api")
PRIVATE = ("/api/", "/scim/")
HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';"
    " img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self';"
    " frame-ancestors 'none'",
}


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    models_transport: httpx.AsyncBaseTransport | None = None,
    identity_transport: httpx2.BaseTransport | None = None,
) -> FastAPI:
    require_ready(settings, "api")
    database = engine or api_engine(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async def intake() -> None:
            while True:
                try:
                    project = settings.webhook.project
                    intake_database = (
                        as_intake(database, project, intake_key(database, settings, project))
                        if project
                        else database
                    )
                    await asyncio.to_thread(raise_findings, intake_database, settings)
                except Exception as error:
                    log.warning("monitor_intake_failed", reason=type(error).__name__)
                await asyncio.sleep(INTAKE_S)

        task = asyncio.create_task(intake())
        yield
        task.cancel()

    app = FastAPI(title="tracer-api", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.channels = load_channels(settings.intake.registry)
    app.state.engine = database
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(core_router, prefix="/api/v1")
    app.include_router(intake_router, prefix="/api/v1")
    app.include_router(package_router, prefix="/api/v1")
    app.include_router(questions_router, prefix="/api/v1")
    app.include_router(tokens_router, prefix="/api/v1")
    app.include_router(mcp_router, prefix="/api/v1")
    app.include_router(models_router, prefix="/api/v1")
    app.include_router(operations_router, prefix="/api/v1")
    app.include_router(scim_router)
    app.add_exception_handler(ScimProblem, problem_response)
    app.state.oidc = (
        OidcClient(
            settings.oidc,
            f"{settings.auth.public_url.rstrip('/')}{SSO_PATH}/callback",
            identity_transport,
        )
        if settings.oidc.enabled
        else None
    )
    app.state.models_http = httpx.AsyncClient(
        base_url=settings.manager.url,
        transport=models_transport,
        verify=client_tls(settings),
        headers={"x-tracer-internal": settings.internal_token.get_secret_value()},
    )
    app.state.default_accounts = bootstrap(app.state.engine, settings)
    app.state.limiter = LoginLimiter(database, settings.auth)

    @app.middleware("http")
    async def protect(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        response.headers.update(HEADERS)
        if settings.secure_cookies:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith(PRIVATE):
            response.headers.setdefault("Cache-Control", "no-store")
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
    settings = get_settings()
    configure_logging(settings)
    app = create_app(settings)
    if settings.load_in_background:
        threading.Timer(2, analyzer).start()
    else:
        analyzer()
    serve(app, settings, settings.auth.listen, settings.auth.port, public=True)
