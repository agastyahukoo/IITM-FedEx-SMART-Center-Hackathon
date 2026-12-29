import asyncio
import json
import re
import secrets
import shutil
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
import structlog
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import Engine

from tracer.common.connections import BY_ID, ONLINE, ConnectionStore, NotAllowed
from tracer.common.logging import configure_logging
from tracer.common.production import require_ready
from tracer.common.sealing import SealError
from tracer.common.settings import Settings, get_settings
from tracer.common.transport import client_tls, serve
from tracer.db.engine import models_engine
from tracer.manager.browse import BrowseError, Browser
from tracer.manager.catalog import CatalogEntry, load_catalog
from tracer.manager.downloads import TERMINAL, DownloadManager
from tracer.manager.fit import assess, headline, kv_for_size, recommend, score
from tracer.manager.local import LocalOllama
from tracer.manager.ollama import InstalledModel, OllamaAdmin, OllamaError
from tracer.manager.probe import Disk, Runner, probe, run_command
from tracer.manager.store import Store
from tracer.manager.verify import Verification, verify_model, verify_online
from tracer.model.client import ModelUnavailable
from tracer.model.online import OnlineClient, digest_of, online_client

MODEL_NAME = r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,200}$"
STREAM_TICK_S = 0.25
OLLAMA_WAIT = 30
UNTESTED = "the model must pass verification before it can be activated"
log = structlog.get_logger()


PROVIDER = f"^(?:ollama|{'|'.join(ONLINE)})$"
KEY = re.compile(r"[\x21-\x7e]{16,400}")


class NameIn(BaseModel):
    name: str = Field(pattern=MODEL_NAME)
    provider: str = Field(default="ollama", pattern=PROVIDER)


class AllowIn(BaseModel):
    allowed: bool


class KeyIn(BaseModel):
    key: SecretStr


class Services:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        ollama: OllamaAdmin,
        browser: Browser,
        runner: Runner = run_command,
        disk: Disk = shutil.disk_usage,
        local: LocalOllama | None = None,
        transports: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.store = Store(engine)
        self.ollama = ollama
        self.browser = browser
        self.runner = runner
        self.disk = disk
        self.catalog = load_catalog(settings.manager.catalog_path)
        self.downloads = DownloadManager(ollama)
        self.verifications: dict[str, dict[str, Any]] = {}
        self.connections = ConnectionStore(engine, settings)
        self.local = local or LocalOllama(settings.manager.ollama_url, settings.manager.start_ollama)
        self.transports = transports or {}

    def online(self, provider: str, name: str) -> OnlineClient:
        key = self.connections.key(provider)
        return online_client(provider, name, key, self.settings.online, self.transports)


def services(request: Request) -> Services:
    found: Services = request.app.state.services
    return found


Svc = Annotated[Services, Depends(services)]


def authorised(request: Request, x_tracer_internal: Annotated[str | None, Header()] = None) -> None:
    held = services(request).settings.accepted("internal_token")
    sent = (x_tracer_internal or "").encode()
    if not any([secrets.compare_digest(sent, expected.encode()) for expected in held]):
        raise HTTPException(status_code=401, detail="internal token required")


def mutable(svc: Svc) -> None:
    if svc.settings.locked:
        raise HTTPException(status_code=423, detail="locked for evaluation")


def downloadable(svc: Svc) -> None:
    if svc.settings.offline:
        raise HTTPException(status_code=409, detail="downloads are disabled because the system is offline")


def permitted(connection_id: str) -> Any:
    def check(svc: Svc) -> None:
        try:
            svc.connections.require(connection_id)
        except NotAllowed as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return Depends(check)


def known(connection_id: str) -> str:
    if connection_id not in BY_ID:
        raise HTTPException(status_code=404, detail="unknown connection")
    return connection_id


def keyed(connection_id: str) -> str:
    if connection_id not in ONLINE:
        raise HTTPException(status_code=404, detail="this connection takes no key")
    return connection_id


Known = Annotated[str, Depends(known)]
Keyed = Annotated[str, Depends(keyed)]


def acting_user(x_tracer_user: Annotated[str | None, Header()] = None) -> str:
    return x_tracer_user or "unknown"


User = Annotated[str, Depends(acting_user)]


def installed_json(
    model: InstalledModel, svc: Svc, verified: dict[tuple[str, str], dict[str, Any]], active: str | None
) -> dict[str, Any]:
    entry = next((e for e in svc.catalog if e.name == model.name), None)
    check = verified.get((model.name, model.digest))
    return {
        "name": model.name,
        "digest": model.digest,
        "size_bytes": model.size_bytes,
        "modified_at": model.modified_at,
        "family": entry.family if entry else model.family,
        "display": entry.display if entry else model.name,
        "licence": entry.licence if entry else None,
        "licence_url": entry.licence_url if entry else None,
        "parameter_size": model.parameter_size,
        "quantisation": model.quantisation,
        "catalogued": entry is not None,
        "verification": check,
        "active": model.name == active,
        "remote": model.remote,
    }


def local_name(active: dict[str, Any] | None) -> str | None:
    return str(active["name"]) if active and active["provider"] == "ollama" else None


def entry_json(entry: CatalogEntry, fit: Any, installed: set[str], active: str | None) -> dict[str, Any]:
    return {
        **entry.model_dump(),
        "fit": {
            "verdict": fit.verdict,
            "estimate_gb": fit.estimate_gb,
            "explanation": fit.explanation,
            "disk_ok": fit.disk_ok,
            "disk_needed_gb": fit.disk_needed_gb,
        },
        "installed": entry.name in installed,
        "active": entry.name == active,
    }


def activate_online(svc: Services, body: NameIn, user: str) -> dict[str, Any]:
    try:
        svc.connections.key(body.provider)
    except NotAllowed as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    digest = digest_of(body.provider)
    verification = svc.store.latest_passed(body.name, digest)
    if verification is None:
        raise HTTPException(status_code=409, detail=UNTESTED)
    terms = "Provider's terms"
    return {
        "active": svc.store.activate(
            body.name, digest, verification, body.provider, terms, user, provider=body.provider
        )
    }


def start_if_needed(svc: Services) -> None:
    try:
        httpx.get(f"{svc.local.url}/api/version", timeout=1).raise_for_status()
    except httpx.HTTPError:
        if svc.local.start():
            log.info("started the installed Ollama")


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    ollama: OllamaAdmin | None = None,
    browser: Browser | None = None,
    runner: Runner = run_command,
    disk: Disk = shutil.disk_usage,
    local: LocalOllama | None = None,
    transports: dict[str, Any] | None = None,
) -> FastAPI:
    require_ready(settings, "models")

    @asynccontextmanager
    async def life(app: FastAPI) -> AsyncIterator[None]:
        starting = asyncio.create_task(asyncio.to_thread(start_if_needed, app.state.services))
        yield
        await starting

    app = FastAPI(
        title="tracer-models",
        docs_url=None,
        redoc_url=None,
        dependencies=[Depends(authorised)],
        lifespan=life if settings.manager.start_ollama else None,
    )
    app.state.services = Services(
        settings,
        engine or models_engine(settings),
        ollama or OllamaAdmin(settings.manager.ollama_url, verify=client_tls(settings)),
        browser or Browser(settings.manager.search_proxy),
        runner,
        disk,
        local,
        transports,
    )

    @app.get("/status")
    async def status(svc: Svc) -> dict[str, Any]:
        try:
            version, reachable = await svc.ollama.version(), True
        except OllamaError:
            version, reachable = None, False
        return {
            "locked": svc.settings.locked,
            "offline": svc.settings.offline,
            "ollama_reachable": reachable,
            "ollama_version": version,
            "ollama_state": svc.local.state(reachable),
            "can_start_ollama": not reachable and svc.local.program() is not None,
            "install_page": svc.local.install_page() if svc.local.managed else None,
            "online_available": svc.settings.online.available and not svc.settings.offline,
        }

    @app.post("/ollama/start", dependencies=[Depends(mutable)])
    async def start_ollama(svc: Svc) -> dict[str, Any]:
        if not svc.local.start():
            raise HTTPException(status_code=409, detail="Ollama is not installed on this computer")
        for _ in range(OLLAMA_WAIT):
            try:
                await svc.ollama.version()
                return {"ollama_state": "running"}
            except OllamaError:
                await asyncio.sleep(0.5)
        return {"ollama_state": svc.local.state(False)}

    @app.get("/connections")
    async def connections(svc: Svc) -> dict[str, Any]:
        return {"connections": svc.connections.listing(), "events": svc.connections.events()}

    @app.put("/connections/{connection_id}", dependencies=[Depends(mutable)])
    async def allow(connection_id: Known, body: AllowIn, svc: Svc, user: User) -> dict[str, Any]:
        try:
            svc.connections.allow(connection_id, body.allowed, user)
        except NotAllowed as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"connections": svc.connections.listing(), "events": svc.connections.events()}

    @app.put("/connections/{connection_id}/key", dependencies=[Depends(mutable)])
    async def save_key(connection_id: Keyed, body: KeyIn, svc: Svc, user: User) -> dict[str, Any]:
        key = body.key.get_secret_value().strip()
        if not KEY.fullmatch(key):
            raise HTTPException(status_code=422, detail="that does not look like a complete key")
        if reason := svc.connections.blocked(connection_id):
            raise HTTPException(status_code=409, detail=reason)
        try:
            svc.connections.save_key(connection_id, key, user)
        except SealError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"connections": svc.connections.listing(), "events": svc.connections.events()}

    @app.delete("/connections/{connection_id}/key", dependencies=[Depends(mutable)])
    async def forget_key(connection_id: Keyed, svc: Svc, user: User) -> dict[str, Any]:
        svc.connections.forget_key(connection_id, user)
        return {"connections": svc.connections.listing(), "events": svc.connections.events()}

    @app.get("/online/{connection_id}/models")
    async def online_models(connection_id: Keyed, svc: Svc) -> dict[str, Any]:
        try:
            found = await svc.online(connection_id, "").models()
        except NotAllowed as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ModelUnavailable as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        active, verified = svc.store.active(), svc.store.verifications()
        return {
            "models": [
                {
                    **model,
                    "provider": connection_id,
                    "verification": verified.get((model["name"], digest_of(connection_id))),
                    "active": bool(
                        active and active["provider"] == connection_id and active["name"] == model["name"]
                    ),
                }
                for model in found
            ]
        }

    @app.get("/hardware")
    async def hardware(svc: Svc) -> dict[str, Any]:
        found = await asyncio.to_thread(probe, svc.settings.manager.model_dir, svc.runner, disk=svc.disk)
        scored = score(svc.catalog, found, svc.settings.model.num_ctx, set())
        return {**found.to_json(), "verdict": headline(found, scored)}

    @app.get("/catalogue")
    async def catalogue(svc: Svc) -> dict[str, Any]:
        found = await asyncio.to_thread(probe, svc.settings.manager.model_dir, svc.runner, disk=svc.disk)
        try:
            installed = {m.name for m in await svc.ollama.installed()}
        except OllamaError:
            installed = set()
        active = svc.store.active()
        scored = score(svc.catalog, found, svc.settings.model.num_ctx, installed)
        name = local_name(active)
        return {
            "models": [entry_json(s.entry, s.fit, installed, name) for s in scored],
            "recommendations": recommend(scored),
        }

    @app.get("/installed")
    async def installed(svc: Svc) -> list[dict[str, Any]]:
        try:
            models = await svc.ollama.installed()
        except OllamaError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        active = svc.store.active()
        verified = svc.store.verifications()
        return [installed_json(m, svc, verified, local_name(active)) for m in models]

    @app.get("/active")
    async def active(svc: Svc) -> dict[str, Any]:
        return {"active": svc.store.active(), "locked": svc.settings.locked}

    @app.get("/fit")
    async def fit(
        svc: Svc,
        size_gb: Annotated[float, Query(gt=0, le=500)],
        kv_kib: Annotated[float | None, Query(gt=0)] = None,
    ) -> dict[str, Any]:
        found = await asyncio.to_thread(probe, svc.settings.manager.model_dir, svc.runner, disk=svc.disk)
        result = assess(size_gb, kv_kib or kv_for_size(size_gb), found, svc.settings.model.num_ctx)
        return {
            "verdict": result.verdict,
            "estimate_gb": result.estimate_gb,
            "explanation": result.explanation,
            "disk_ok": result.disk_ok,
            "disk_needed_gb": result.disk_needed_gb,
        }

    @app.get("/browse", dependencies=[Depends(downloadable), permitted("model_search")])
    async def browse(
        svc: Svc,
        source: Annotated[str, Query(pattern="^(ollama|huggingface)$")],
        q: Annotated[str, Query(min_length=2, max_length=80)],
    ) -> dict[str, Any]:
        try:
            items = await (
                svc.browser.search_ollama(q) if source == "ollama" else svc.browser.search_huggingface(q)
            )
        except BrowseError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"items": items, "verified": False}

    @app.get("/browse/variants", dependencies=[Depends(downloadable), permitted("model_search")])
    async def variants(
        svc: Svc,
        source: Annotated[str, Query(pattern="^(ollama|huggingface)$")],
        ref: Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,150}$")],
    ) -> dict[str, Any]:
        found = await asyncio.to_thread(probe, svc.settings.manager.model_dir, svc.runner, disk=svc.disk)
        try:
            items = await (
                svc.browser.ollama_tags(ref) if source == "ollama" else svc.browser.huggingface_files(ref)
            )
        except BrowseError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        for item in items:
            size = item["size_gb"]
            item["fit"] = None
            if size:
                result = assess(size, kv_for_size(size), found, svc.settings.model.num_ctx)
                item["fit"] = {
                    "verdict": result.verdict,
                    "estimate_gb": result.estimate_gb,
                    "explanation": result.explanation,
                    "disk_ok": result.disk_ok,
                    "disk_needed_gb": result.disk_needed_gb,
                }
        return {"items": items, "verified": False}

    @app.post(
        "/downloads",
        dependencies=[Depends(mutable), Depends(downloadable), permitted("model_downloads")],
    )
    async def start_download(body: NameIn, svc: Svc) -> dict[str, Any]:
        try:
            return svc.downloads.start(body.name).snapshot()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/downloads")
    async def list_downloads(svc: Svc) -> list[dict[str, Any]]:
        return svc.downloads.listing()

    @app.post("/downloads/{download_id}/cancel", dependencies=[Depends(mutable)])
    async def cancel_download(download_id: str, svc: Svc) -> dict[str, Any]:
        job = await svc.downloads.cancel(download_id)
        if job is None:
            raise HTTPException(status_code=404, detail="unknown download")
        return job.snapshot()

    @app.get("/downloads/{download_id}/events")
    async def download_events(download_id: str, svc: Svc) -> StreamingResponse:
        job = svc.downloads.get(download_id)
        if job is None:
            raise HTTPException(status_code=404, detail="unknown download")

        async def stream() -> AsyncIterator[str]:
            seen = -1
            while True:
                if job.version != seen:
                    seen = job.version
                    yield f"data: {json.dumps(job.snapshot())}\n\n"
                    if job.state in TERMINAL:
                        return
                job.changed.clear()
                try:
                    await asyncio.wait_for(job.changed.wait(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(STREAM_TICK_S)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    @app.delete("/installed", dependencies=[Depends(mutable)])
    async def remove(name: Annotated[str, Query(pattern=MODEL_NAME)], svc: Svc) -> dict[str, str]:
        current = svc.store.active()
        if local_name(current) == name:
            raise HTTPException(status_code=409, detail="the active model cannot be deleted")
        try:
            await svc.ollama.delete(name)
        except OllamaError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"deleted": name}

    async def tested(svc: Services, name: str, provider: str) -> Verification:
        limit = svc.settings.manager.verify_timeout_s
        if provider != "ollama":
            return await verify_online(svc.online(provider, name), name, digest_of(provider), limit)
        await allowed_away(svc, name)
        return await verify_model(svc.ollama, name, limit)

    async def allowed_away(svc: Services, name: str) -> None:
        found = next((m for m in await svc.ollama.installed() if m.name == name), None)
        if found is not None and found.remote:
            svc.connections.require("ollama_cloud")

    async def run_verification(svc: Services, job_id: str, body: NameIn, user: str) -> None:
        job = svc.verifications[job_id]
        try:
            result = await tested(svc, body.name, body.provider)
        except (OllamaError, NotAllowed) as error:
            job.update(state="error", error=str(error))
            return
        if result.digest:
            svc.store.save_verification(result, user)
        job.update(state="done", result=result.to_json())

    @app.post("/verifications", dependencies=[Depends(mutable)])
    async def start_verification(body: NameIn, svc: Svc, user: User) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        svc.verifications[job_id] = {"verification_id": job_id, "name": body.name, "state": "running"}
        asyncio.create_task(run_verification(svc, job_id, body, user))
        return svc.verifications[job_id]

    @app.get("/verifications/{job_id}")
    async def verification(job_id: str, svc: Svc) -> dict[str, Any]:
        job = svc.verifications.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="unknown verification")
        return job

    @app.post("/active", dependencies=[Depends(mutable)])
    async def activate(body: NameIn, svc: Svc, user: User) -> dict[str, Any]:
        if body.provider != "ollama":
            return activate_online(svc, body, user)
        try:
            await allowed_away(svc, body.name)
            models = {m.name: m for m in await svc.ollama.installed()}
        except OllamaError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        except NotAllowed as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        found = models.get(body.name)
        if found is None:
            raise HTTPException(status_code=404, detail="the model is not installed")
        verification = svc.store.latest_passed(found.name, found.digest)
        if verification is None:
            raise HTTPException(status_code=409, detail=UNTESTED)
        entry = next((e for e in svc.catalog if e.name == found.name), None)
        profile = svc.store.activate(
            found.name,
            found.digest,
            verification,
            entry.family if entry else found.family,
            entry.licence if entry else None,
            user,
        )
        return {"active": profile}

    return app


def run() -> None:
    settings = get_settings()
    configure_logging(settings)
    serve(create_app(settings), settings, settings.manager.listen, settings.manager.port)
