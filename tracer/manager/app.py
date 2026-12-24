import asyncio
import json
import secrets
import shutil
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from tracer.common.logging import configure_logging
from tracer.common.settings import Settings, get_settings
from tracer.db.engine import models_engine
from tracer.manager.browse import BrowseError, Browser
from tracer.manager.catalog import CatalogEntry, load_catalog
from tracer.manager.downloads import TERMINAL, DownloadManager
from tracer.manager.fit import assess, headline, kv_for_size, recommend, score
from tracer.manager.ollama import InstalledModel, OllamaAdmin, OllamaError
from tracer.manager.probe import Disk, Runner, probe, run_command
from tracer.manager.store import Store
from tracer.manager.verify import verify_model

MODEL_NAME = r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,200}$"
STREAM_TICK_S = 0.25


class NameIn(BaseModel):
    name: str = Field(pattern=MODEL_NAME)


class Services:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        ollama: OllamaAdmin,
        browser: Browser,
        runner: Runner = run_command,
        disk: Disk = shutil.disk_usage,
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


def services(request: Request) -> Services:
    found: Services = request.app.state.services
    return found


Svc = Annotated[Services, Depends(services)]


def authorised(request: Request, x_tracer_internal: Annotated[str | None, Header()] = None) -> None:
    expected = services(request).settings.internal_token.get_secret_value()
    if not x_tracer_internal or not secrets.compare_digest(x_tracer_internal, expected):
        raise HTTPException(status_code=401, detail="internal token required")


def mutable(svc: Svc) -> None:
    if svc.settings.locked:
        raise HTTPException(status_code=423, detail="locked for evaluation")


def downloadable(svc: Svc) -> None:
    if svc.settings.offline:
        raise HTTPException(status_code=409, detail="downloads are disabled because the system is offline")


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
    }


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


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    ollama: OllamaAdmin | None = None,
    browser: Browser | None = None,
    runner: Runner = run_command,
    disk: Disk = shutil.disk_usage,
) -> FastAPI:
    app = FastAPI(title="tracer-models", docs_url=None, redoc_url=None, dependencies=[Depends(authorised)])
    app.state.services = Services(
        settings,
        engine or models_engine(settings),
        ollama or OllamaAdmin(settings.manager.ollama_url),
        browser or Browser(settings.manager.search_proxy),
        runner,
        disk,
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
        name = active["name"] if active else None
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
        return [installed_json(m, svc, verified, active["name"] if active else None) for m in models]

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

    @app.get("/browse", dependencies=[Depends(downloadable)])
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

    @app.get("/browse/variants", dependencies=[Depends(downloadable)])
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

    @app.post("/downloads", dependencies=[Depends(mutable), Depends(downloadable)])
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
        if current and current["name"] == name:
            raise HTTPException(status_code=409, detail="the active model cannot be deleted")
        try:
            await svc.ollama.delete(name)
        except OllamaError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"deleted": name}

    async def run_verification(svc: Services, job_id: str, name: str, user: str) -> None:
        job = svc.verifications[job_id]
        try:
            result = await verify_model(svc.ollama, name, svc.settings.manager.verify_timeout_s)
        except OllamaError as error:
            job.update(state="error", error=str(error))
            return
        if result.digest:
            svc.store.save_verification(result, user)
        job.update(state="done", result=result.to_json())

    @app.post("/verifications", dependencies=[Depends(mutable)])
    async def start_verification(body: NameIn, svc: Svc, user: User) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        svc.verifications[job_id] = {"verification_id": job_id, "name": body.name, "state": "running"}
        asyncio.create_task(run_verification(svc, job_id, body.name, user))
        return svc.verifications[job_id]

    @app.get("/verifications/{job_id}")
    async def verification(job_id: str, svc: Svc) -> dict[str, Any]:
        job = svc.verifications.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="unknown verification")
        return job

    @app.post("/active", dependencies=[Depends(mutable)])
    async def activate(body: NameIn, svc: Svc, user: User) -> dict[str, Any]:
        try:
            models = {m.name: m for m in await svc.ollama.installed()}
        except OllamaError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        found = models.get(body.name)
        if found is None:
            raise HTTPException(status_code=404, detail="the model is not installed")
        verification = svc.store.latest_passed(found.name, found.digest)
        if verification is None:
            raise HTTPException(
                status_code=409, detail="the model must pass verification before it can be activated"
            )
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
    configure_logging()
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.manager.listen, port=8090)
