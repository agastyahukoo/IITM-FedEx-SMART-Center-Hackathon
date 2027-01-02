"""Model servers that people run themselves: llama.cpp, vLLM, LM Studio and anything that speaks the same API."""

import hashlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import Engine, text

from tracer.common.egress import DomainStore, HostRefused, never, place_of
from tracer.common.sealing import SealError, seal, unseal
from tracer.common.settings import Settings

PREFIX = "srv_"
MOST_SERVERS = 20


class BadAddress(ValueError):
    """The address of a model server cannot be used."""


def is_server(provider: str) -> bool:
    return provider.startswith(PREFIX)


def normal_address(written: str) -> str:
    """`gpu-box:8000/v1/` and `http://gpu-box:8000` are the same server."""
    held = written.strip()
    parts = urlsplit(held if "://" in held else f"http://{held}")
    try:
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError as error:
        raise BadAddress("The port in this address is not a number from 1 to 65535.") from error
    if parts.scheme not in {"http", "https"} or not host or any(c.isspace() for c in host):
        raise BadAddress("Write the address of the server, such as http://127.0.0.1:8080.")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise BadAddress("Leave keys and options out of the address. A key has its own field.")
    if never(host):
        raise BadAddress("This address cannot be used.")
    if place_of(host) == "internet" and parts.scheme != "https":
        raise BadAddress("A server on the internet needs an https address.")
    path = parts.path.rstrip("/").removesuffix("/v1").rstrip("/")
    shown = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{shown}{f':{port}' if port else ''}{path}"


def id_of(address: str) -> str:
    return PREFIX + hashlib.sha256(address.encode()).hexdigest()[:10]


@dataclass(frozen=True)
class Server:
    server_id: str
    address: str
    label: str = ""
    configured: bool = False
    key_hint: str | None = None

    @property
    def host(self) -> str:
        return urlsplit(self.address).hostname or ""

    @property
    def outside(self) -> str | None:
        """The host that evidence leaves for, when the server is not on this computer or network."""
        return self.host if place_of(self.host) == "internet" else None


class ServerStore:
    def __init__(self, engine: Engine, settings: Settings) -> None:
        self.engine = engine
        self.settings = settings
        self.domains = DomainStore(engine, settings)

    def configured(self) -> list[Server]:
        found = [normal_address(a) for a in self.settings.servers.addresses]
        return [Server(id_of(a), a, configured=True) for a in dict.fromkeys(found)]

    def listing(self) -> list[Server]:
        known = self.configured()
        if not self.settings.servers.custom:
            return known
        with self.engine.connect() as connection:
            rows = connection.execute(
                text("select server_id, address, label, key_hint from model_servers order by added_at")
            ).all()
        held = {s.server_id for s in known}
        return known + [Server(r[0], r[1], r[2], False, r[3]) for r in rows if r[0] not in held]

    def get(self, server_id: str) -> Server:
        found = next((s for s in self.listing() if s.server_id == server_id), None)
        if found is None:
            raise HostRefused("This model server is no longer set up in Tracer.")
        if not found.configured:
            self.domains.require(found.host)
        return found

    def key(self, server: Server) -> str:
        if server.configured:
            return self.settings.servers.key.get_secret_value()
        with self.engine.connect() as connection:
            sealed = connection.scalar(
                text("select sealed_key from model_servers where server_id = :i"), {"i": server.server_id}
            )
        if not sealed:
            return ""
        try:
            return unseal(str(sealed), self.settings.accepted("connection_key"))
        except SealError as error:
            raise HostRefused(str(error)) from error

    def add(self, written: str, label: str, key: str, user: str) -> Server:
        if not self.settings.servers.custom:
            raise HostRefused("Model servers are fixed by this system's configuration.")
        address = normal_address(written)
        server = Server(id_of(address), address, label.strip()[:60], key_hint=key[-4:] or None)
        self.domains.require(server.host)
        if len(self.listing()) >= MOST_SERVERS:
            raise BadAddress(f"Tracer holds at most {MOST_SERVERS} model servers.")
        sealed = seal(key, self.settings.accepted("connection_key")) if key else None
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "insert into model_servers (server_id, address, label, sealed_key, key_hint, added_by)"
                    " values (:i, :a, :l, :s, :h, :u) on conflict (server_id) do update set"
                    " label = excluded.label, sealed_key = excluded.sealed_key, key_hint = excluded.key_hint,"
                    " added_by = excluded.added_by"
                ),
                {
                    "i": server.server_id,
                    "a": address,
                    "l": server.label,
                    "s": sealed,
                    "h": server.key_hint,
                    "u": user,
                },
            )
            DomainStore.record(connection, f"added the model server {address}", user)
        return server

    def remove(self, server_id: str, user: str) -> bool:
        with self.engine.begin() as connection:
            address: Any = connection.scalar(
                text("delete from model_servers where server_id = :i returning address"), {"i": server_id}
            )
            if address:
                DomainStore.record(connection, f"removed the model server {address}", user)
        return bool(address)
