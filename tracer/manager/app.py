import asyncio
import json
import re
import secrets
import shutil
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Any, Literal

import httpx
import structlog
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import Engine

from tracer.common.connections import AGENT_IDS, BY_ID, ONLINE, ConnectionStore, NotAllowed
from tracer.common.egress import HostRefused, NotADomain
from tracer.common.logging import configure_logging
from tracer.common.production import require_ready
from tracer.common.sealing import SealError
from tracer.common.servers import BadAddress, Server, ServerStore, is_server
from tracer.common.settings import Settings, get_settings
from tracer.common.transport import client_tls, serve
from tracer.db.engine import models_engine
from tracer.manager.agents import AGENTS, Agent, AgentClient
from tracer.manager.browse import BrowseError, Browser
from tracer.manager.catalog import CatalogEntry, load_catalog
from tracer.manager.downloads import TERMINAL, DownloadManager
from tracer.manager.fit import assess, headline, kv_for_size, recommend, score
from tracer.manager.local import LocalOllama
from tracer.manager.notify import BadChannel, Notifier
from tracer.manager.ollama import InstalledModel, LoadedModel, OllamaAdmin, OllamaError
from tracer.manager.probe import Disk, Runner, probe, run_command
from tracer.manager.store import Store
from tracer.manager.verify import Verification, verify_model, verify_online, verify_server
from tracer.model.client import ModelClient, ModelTimeout, ModelUnavailable, OllamaClient
from tracer.model.online import OnlineClient, digest_of, online_client
from tracer.model.server import LABELS, ServerClient

MODEL_NAME = r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,200}$"
STREAM_TICK_S = 0.25
OLLAMA_WAIT = 30
EJECT_WAIT = 20
GB_PER_BILLION = 0.62
UNTESTED = "the model must pass verification before it can be activated"
log = structlog.get_logger()


PROVIDER = f"^(?:ollama|srv_[0-9a-f]{{10}}|{'|'.join((*ONLINE, *AGENT_IDS))})$"
KEY = re.compile(r"[\x21-\x7e]{16,400}")


class NameIn(BaseModel):
    name: str = Field(pattern=MODEL_NAME)
    provider: str = Field(default="ollama", pattern=PROVIDER)


class AllowIn(BaseModel):
    allowed: bool


class KeyIn(BaseModel):
    key: SecretStr


class DomainIn(BaseModel):
    domain: str = Field(min_length=1, max_length=300)
    note: str = Field(default="", max_length=200)


class ServerIn(BaseModel):
    address: str = Field(min_length=1, max_length=300)
    label: str = Field(default="", max_length=60)
    key: SecretStr = SecretStr("")


class ChannelIn(BaseModel):
    kind: Literal["slack", "teams", "webhook"]
    address: SecretStr = Field(max_length=2000)
    label: str = Field(default="", max_length=60)
    project: str | None = Field(default=None, max_length=200)
    when: Literal["incidents", "all"] = "incidents"
    detail: bool = False
    allow_domain: bool = False


class CompleteIn(BaseModel):
    """A question for one assistant, or for the active model when none is named."""

    provider: str | None = Field(default=None, pattern=f"^(?:{'|'.join(AGENT_IDS)})$")
    name: str = Field(default="active", pattern=MODEL_NAME)
    system: str = Field(max_length=100_000)
    user: str = Field(max_length=400_000)
    answer_schema: dict[str, Any]
    max_output_tokens: int = Field(ge=1, le=20_000)
    timeout_s: float = Field(ge=1, le=900)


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
        agents: dict[str, Agent] | None = None,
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
        manager = settings.manager
        self.local = local or LocalOllama(
            manager.ollama_url, manager.start_ollama, own=manager.ollama_program
        )
        self.transports = transports or {}
        self.servers = ServerStore(engine, settings)
        self.notifier = Notifier(engine, settings, self.transports.get("notices"))
        self.agents = agents or {name: Agent(kind) for name, kind in AGENTS.items()}

    def server(self, server: Server, name: str = "") -> ServerClient:
        key = self.servers.key(server)
        transport = self.transports.get("server")
        return ServerClient(server, name, key, self.settings.model, transport, client_tls(self.settings))

    def agent(self, provider: str) -> Agent:
        """The installed assistant, once an administrator has agreed that evidence may go to its company."""
        self.connections.require(provider)
        return self.agents[provider]

    def active_client(self) -> ModelClient:
        """The model an administrator chose, or the pinned one where the settings are locked."""
        pinned = self.settings.model
        if self.settings.locked and pinned.enabled and pinned.digest:
            config = pinned.model_copy(update={"url": self.settings.manager.ollama_url})
            return OllamaClient(config, self.transports.get("ollama"), client_tls(self.settings))
        active = self.store.active()
        if active is None or self.settings.locked or not pinned.enabled:
            raise ModelUnavailable("No model is active.")
        provider, name = active["provider"], active["name"]
        if is_server(provider):
            return self.server(self.servers.get(provider), name)
        if provider in AGENT_IDS:
            return AgentClient(self.agent(provider), name)
        if provider != "ollama":
            return self.online(provider, name)
        chosen = {"name": name, "digest": active["digest"], "url": self.settings.manager.ollama_url}
        config = self.settings.model.model_copy(update=chosen)
        return OllamaClient(config, self.transports.get("ollama"), client_tls(self.settings))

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
    model: InstalledModel,
    svc: Svc,
    verified: dict[tuple[str, str], dict[str, Any]],
    active: str | None,
    loaded: dict[str, LoadedModel],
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
        "loaded": asdict(loaded[model.name]) if model.name in loaded else None,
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


async def activate_server(svc: Services, body: NameIn, user: str) -> dict[str, Any]:
    try:
        info = await svc.server(svc.servers.get(body.provider), body.name).info()
    except HostRefused as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ModelUnavailable as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    verification = svc.store.latest_passed(body.name, info.digest)
    if verification is None:
        raise HTTPException(status_code=409, detail=UNTESTED)
    return {
        "active": svc.store.activate(
            body.name, info.digest, verification, None, None, user, provider=body.provider
        )
    }


def activate_online(svc: Services, body: NameIn, user: str) -> dict[str, Any]:
    try:
        if body.provider in AGENT_IDS:
            svc.connections.require(body.provider)
        else:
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
            log.info("started Ollama", program=str(svc.local.program()))


def create_app(
    settings: Settings,
    engine: Engine | None = None,
    ollama: OllamaAdmin | None = None,
    browser: Browser | None = None,
    runner: Runner = run_command,
    disk: Disk = shutil.disk_usage,
    local: LocalOllama | None = None,
    transports: dict[str, Any] | None = None,
    agents: dict[str, Agent] | None = None,
) -> FastAPI:
    require_ready(settings, "models")

    @asynccontextmanager
    async def life(app: FastAPI) -> AsyncIterator[None]:
        svc: Services = app.state.services
        sending = asyncio.create_task(svc.notifier.keep_sending())
        if settings.manager.start_ollama:
            await asyncio.to_thread(start_if_needed, svc)
        yield
        sending.cancel()
        svc.local.stop()

    app = FastAPI(
        title="tracer-models",
        docs_url=None,
        redoc_url=None,
        dependencies=[Depends(authorised)],
        lifespan=life,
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
        agents,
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
            "agents_available": svc.settings.manager.agents and not svc.settings.offline,
            "custom_servers": svc.settings.servers.custom,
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

    async def described(
        svc: Services, server: Server, verified: dict[tuple[str, str], Any], active: Any
    ) -> dict[str, Any]:
        """A server, what it is and what it holds, or why it cannot be used right now."""
        held: dict[str, Any] = {
            "server_id": server.server_id,
            "address": server.address,
            "label": server.label or server.host,
            "configured": server.configured,
            "key_hint": server.key_hint,
            "outside": server.outside,
            "kind": None,
            "version": None,
            "state": "unreachable",
            "problem": None,
            "models": [],
        }
        try:
            found = await svc.server(svc.servers.get(server.server_id)).look()
        except (HostRefused, ModelUnavailable) as error:
            return held | {"problem": str(error)}
        using = active["name"] if active and active["provider"] == server.server_id else None
        return held | {
            "kind": found.kind,
            "label": server.label or LABELS[found.kind],
            "version": found.version,
            "state": "loading" if found.loading else "running",
            "models": [
                {
                    "name": m.name,
                    "display": m.name,
                    "provider": server.server_id,
                    "context": m.context,
                    "verification": verified.get((m.name, m.fingerprint)),
                    "active": m.name == using,
                }
                for m in found.models
            ],
        }

    @app.get("/servers")
    async def servers(svc: Svc) -> dict[str, Any]:
        active, verified = svc.store.active(), svc.store.verifications()
        found = await asyncio.gather(*(described(svc, s, verified, active) for s in svc.servers.listing()))
        return {"servers": found, "custom": svc.settings.servers.custom}

    @app.post("/servers", dependencies=[Depends(mutable)])
    async def add_server(body: ServerIn, svc: Svc, user: User) -> dict[str, Any]:
        key = body.key.get_secret_value().strip()
        try:
            added = svc.servers.add(body.address, body.label, key, user)
        except BadAddress as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (HostRefused, SealError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"server_id": added.server_id, **(await servers(svc))}

    @app.delete("/servers/{server_id}", dependencies=[Depends(mutable)])
    async def remove_server(server_id: str, svc: Svc, user: User) -> dict[str, Any]:
        active = svc.store.active()
        if active and active["provider"] == server_id:
            raise HTTPException(status_code=409, detail="Tracer is using a model on this server")
        if not svc.servers.remove(server_id, user):
            raise HTTPException(status_code=404, detail="unknown model server")
        return await servers(svc)

    @app.get("/agents")
    async def agents_found(svc: Svc) -> dict[str, Any]:
        if not svc.settings.manager.agents:
            return {"agents": []}
        states = await asyncio.gather(*(agent.state() for agent in svc.agents.values()))
        active, verified = svc.store.active(), svc.store.verifications()
        for state in states:
            provider = state["provider"]
            state["allowed"] = svc.connections.allowed(provider)
            state["models"] = [
                {
                    "name": name,
                    "display": display,
                    "provider": provider,
                    "verification": verified.get((name, digest_of(provider))),
                    "active": bool(active and active["provider"] == provider and active["name"] == name),
                }
                for name, display in AGENTS[provider].models
            ]
        return {"agents": states}

    @app.post("/complete")
    async def complete(body: CompleteIn, svc: Svc) -> dict[str, Any]:
        """Put one question to an assistant that only this service may start, or to the active model."""
        try:
            client = (
                AgentClient(svc.agent(body.provider), body.name) if body.provider else svc.active_client()
            )
            result = await client.complete(
                body.system, body.user, body.answer_schema, body.max_output_tokens, body.timeout_s
            )
        except (NotAllowed, HostRefused) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ModelTimeout as error:
            raise HTTPException(status_code=504, detail=str(error)) from error
        except ModelUnavailable as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return vars(result)

    def network(svc: Services) -> dict[str, Any]:
        return {
            "domains": [d.to_json() for d in svc.servers.domains.listing()],
            "editable": svc.settings.egress.editable and not svc.settings.locked,
            "offline": svc.settings.offline,
        }

    @app.get("/network")
    async def read_network(svc: Svc) -> dict[str, Any]:
        return network(svc)

    @app.post("/network", dependencies=[Depends(mutable)])
    async def allow_domain(body: DomainIn, svc: Svc, user: User) -> dict[str, Any]:
        try:
            added = svc.servers.domains.add(body.domain, body.note, user)
        except NotADomain as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except HostRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"added": added, **network(svc)}

    @app.delete("/network", dependencies=[Depends(mutable)])
    async def stop_domain(
        domain: Annotated[str, Query(max_length=300)], svc: Svc, user: User
    ) -> dict[str, Any]:
        if not svc.servers.domains.remove(domain, user):
            raise HTTPException(status_code=404, detail="this domain is not on the list")
        return network(svc)

    @app.get("/notifications")
    async def notifications(svc: Svc) -> dict[str, Any]:
        return {"channels": svc.notifier.listing()}

    @app.post("/notifications")
    async def add_channel(body: ChannelIn, svc: Svc, user: User) -> dict[str, Any]:
        try:
            added = svc.notifier.add(
                body.kind,
                body.address.get_secret_value(),
                user,
                body.label,
                body.project,
                body.when,
                body.detail,
                body.allow_domain,
            )
        except (BadChannel, NotADomain) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (HostRefused, SealError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {**added, "channels": svc.notifier.listing()}

    @app.post("/notifications/{channel_id}/test")
    async def test_channel(channel_id: str, svc: Svc) -> dict[str, Any]:
        if not svc.notifier.try_out(channel_id):
            raise HTTPException(status_code=404, detail="unknown notification channel")
        return {"channels": svc.notifier.listing()}

    @app.delete("/notifications/{channel_id}")
    async def remove_channel(channel_id: str, svc: Svc, user: User) -> dict[str, Any]:
        if not svc.notifier.remove(channel_id, user):
            raise HTTPException(status_code=404, detail="unknown notification channel")
        return {"channels": svc.notifier.listing()}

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
        try:
            loaded = await svc.ollama.loaded()
        except OllamaError:
            loaded = {}
        return [installed_json(m, svc, verified, local_name(active), loaded) for m in models]

    @app.post("/installed/eject", dependencies=[Depends(mutable)])
    async def eject(body: NameIn, svc: Svc) -> dict[str, Any]:
        try:
            if body.name not in await svc.ollama.loaded():
                return {"ejected": body.name, "freed": True}
            await svc.ollama.eject(body.name)
            for _ in range(EJECT_WAIT):
                if body.name not in await svc.ollama.loaded():
                    return {"ejected": body.name, "freed": True}
                await asyncio.sleep(0.25)
        except OllamaError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        return {"ejected": body.name, "freed": False}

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
        q: Annotated[str, Query(max_length=80)] = "",
        sort: Annotated[str, Query(pattern="^(downloads|likes|updated)$")] = "downloads",
    ) -> dict[str, Any]:
        try:
            items = await (
                svc.browser.search_ollama(q, sort)
                if source == "ollama"
                else svc.browser.search_huggingface(q, sort)
            )
        except BrowseError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        found = await asyncio.to_thread(probe, svc.settings.manager.model_dir, svc.runner, disk=svc.disk)
        for item in items:
            # The size of a usual four-bit version, so that a list can be narrowed before one is opened.
            sizes = [round(b * GB_PER_BILLION, 2) for b in item["parameters_b"]]
            fits = [assess(s, kv_for_size(s), found, svc.settings.model.num_ctx) for s in sizes]
            item["fits"] = any(f.verdict != "wont_fit" and f.disk_ok for f in fits) if fits else None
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
        if is_server(provider):
            client = svc.server(svc.servers.get(provider), name)
            return await verify_server(client, name, svc.settings.model.num_ctx, limit)
        if provider in AGENT_IDS:
            agent = AgentClient(svc.agent(provider), name)
            return await verify_online(agent, name, digest_of(provider), limit)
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
        except (OllamaError, NotAllowed, HostRefused) as error:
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
        if is_server(body.provider):
            return await activate_server(svc, body, user)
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
