import asyncio
from dataclasses import dataclass, replace
from typing import Any

import httpx
import structlog
from sqlalchemy import Engine, text

from tracer.common.connections import AGENT_IDS, BY_ID, ConnectionStore, NotAllowed
from tracer.common.egress import HostRefused
from tracer.common.servers import ServerStore, is_server
from tracer.common.settings import Settings
from tracer.common.transport import client_tls
from tracer.model.client import (
    DisabledModelClient,
    ModelClient,
    ModelDigestMismatch,
    ModelUnavailable,
    OllamaClient,
)
from tracer.model.online import online_client, queued
from tracer.model.relay import RelayClient
from tracer.model.server import ServerClient
from tracer.worker.deps import Deps

log = structlog.get_logger()


@dataclass(frozen=True)
class Profile:
    profile_id: str
    name: str
    digest: str
    provider: str = "ollama"


def active_profile(engine: Engine) -> Profile | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "select p.profile_id, p.model_name, p.digest, p.provider from active_model a"
                " join model_profiles p using (profile_id)"
            )
        ).first()
    return Profile(*row) if row else None


def recorded_profile(engine: Engine, run_id: str) -> Profile | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "select p.profile_id, p.model_name, p.digest, p.provider from runs r"
                " join model_profiles p on p.profile_id = r.model_profile_id where r.run_id = :r"
            ),
            {"r": run_id},
        ).first()
    return Profile(*row) if row else None


def record_profile(engine: Engine, run_id: str, profile_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("update runs set model_profile_id = :p where run_id = :r and model_profile_id is null"),
            {"p": profile_id, "r": run_id},
        )


class ModelRouter:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        transport: httpx.AsyncBaseTransport | None = None,
        slots: asyncio.Semaphore | None = None,
        transports: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.transport = transport
        self.slots = slots or asyncio.Semaphore(settings.model.in_flight)
        self.connections = ConnectionStore(engine, settings)
        self.transports = transports
        self.clients: dict[tuple[str, str], OllamaClient] = {}
        self.servers = ServerStore(engine, settings)
        self.server_slots: dict[str, asyncio.Semaphore] = {}

    def profile_for(self, run_id: str) -> Profile | None:
        if self.settings.locked or not self.settings.model.enabled:
            return None
        return recorded_profile(self.engine, run_id) or active_profile(self.engine)

    def online(self, profile: Profile) -> ModelClient:
        try:
            key = self.connections.key(profile.provider)
        except NotAllowed as error:
            return self.unusable(profile, str(error))
        client = online_client(profile.provider, profile.name, key, self.settings.online, self.transports)
        return queued(client, self.slots)

    def agent(self, profile: Profile) -> ModelClient:
        try:
            self.connections.require(profile.provider)
        except NotAllowed as error:
            return self.unusable(profile, str(error))
        transport = (self.transports or {}).get("relay")
        host = BY_ID[profile.provider].hosts[0]
        client = RelayClient(self.settings, profile.provider, profile.name, host, transport)
        return queued(client, self.slots)

    async def server(self, profile: Profile) -> ModelClient:
        """A model server takes as many questions at once as it says it can, so runs need not queue for it."""
        transport = (self.transports or {}).get("server")
        try:
            server = self.servers.get(profile.provider)
            client = ServerClient(
                server,
                profile.name,
                self.servers.key(server),
                self.settings.model,
                transport,
                client_tls(self.settings),
                profile.digest,
            )
            await client.verify()
        except (HostRefused, ModelUnavailable, ModelDigestMismatch) as error:
            return self.unusable(profile, str(error))
        together = client.looked.together if client.looked else 1
        slots = self.server_slots.setdefault(
            server.server_id, asyncio.Semaphore(max(together, self.settings.model.in_flight))
        )
        return queued(client, slots)

    def unusable(self, profile: Profile, reason: str) -> ModelClient:
        log.error(
            "active model profile unusable, run will be degraded",
            profile=profile.profile_id,
            reason=reason,
        )
        return DisabledModelClient()

    async def client_for(self, profile: Profile) -> ModelClient:
        if is_server(profile.provider):
            return await self.server(profile)
        if profile.provider in AGENT_IDS:
            return self.agent(profile)
        if profile.provider != "ollama":
            return self.online(profile)
        key = (profile.name, profile.digest)
        if key not in self.clients:
            config = self.settings.model.model_copy(update={"name": profile.name, "digest": profile.digest})
            self.clients[key] = OllamaClient(config, self.transport, client_tls(self.settings), self.slots)
        client = self.clients[key]
        try:
            info = await client.verify()
            if info.external:
                self.connections.require("ollama_cloud")
        except (ModelUnavailable, ModelDigestMismatch, NotAllowed) as error:
            return self.unusable(profile, str(error))
        return client

    async def deps_for(self, base: Deps, run_id: str) -> Deps:
        profile = self.profile_for(run_id)
        if profile is None:
            return base
        record_profile(self.engine, run_id, profile.profile_id)
        return replace(base, model=await self.client_for(profile))
