import ssl
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI

from tracer.common.settings import Settings


def public_tls(authority: Path | None) -> ssl.SSLContext | bool:
    if authority is None:
        return True
    trusted = ssl.create_default_context()
    trusted.load_verify_locations(cafile=str(authority))
    return trusted


def client_tls(settings: Settings) -> ssl.SSLContext | bool:
    authority = settings.transport.authority
    return ssl.create_default_context(cafile=str(authority)) if authority else True


def server_options(settings: Settings, public: bool = False) -> dict[str, Any]:
    transport = settings.transport
    proxies = settings.auth.trusted_proxies if public else ""
    options: dict[str, Any] = {"proxy_headers": bool(proxies), "server_header": False}
    if proxies:
        options["forwarded_allow_ips"] = proxies
    if transport.mode == "tls":
        options |= {"ssl_certfile": transport.certificate, "ssl_keyfile": transport.key}
    return options


def serve(app: FastAPI, settings: Settings, host: str, port: int, public: bool = False) -> None:
    uvicorn.run(app, host=host, port=port, **server_options(settings, public))
