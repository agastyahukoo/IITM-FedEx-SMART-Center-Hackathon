import json
import re
import secrets
from collections.abc import AsyncIterator
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import Engine, text

from tracer.api.deps import (
    USERNAME,
    Principal,
    current_principal,
    get_engine,
    get_settings_dep,
    has_accounts,
    hasher,
    require_admin,
    require_admin_reader,
    require_online,
    require_unlocked,
)
from tracer.common.settings import Settings
from tracer.db.access import as_session

router = APIRouter()
Engines = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings_dep)]
Reader = Annotated[Principal, Depends(current_principal)]
AdminRead = Annotated[Principal, Depends(require_admin_reader)]
ModelName = Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,200}$")]
ONBOARDING_KEY = "onboarding"
MIN_PASSWORD = 10
LAST_STEP = 4
UNREACHABLE = "The model service is not reachable."


class SetupStateIn(BaseModel):
    step: int = Field(ge=1, le=LAST_STEP)
    model_name: str | None = Field(default=None, max_length=200)


class SetupCompleteIn(BaseModel):
    rules_only: bool = False


class ReviewerIn(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(min_length=MIN_PASSWORD, max_length=200)


class NameIn(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,200}$")
    provider: str = Field(default="ollama", pattern=r"^[a-z0-9_]{3,20}$")


class AllowIn(BaseModel):
    allowed: bool


class DomainIn(BaseModel):
    domain: str = Field(min_length=1, max_length=300)
    note: str = Field(default="", max_length=200)


class ServerIn(BaseModel):
    address: str = Field(min_length=1, max_length=300)
    label: str = Field(default="", max_length=60)
    key: SecretStr = Field(default=SecretStr(""), max_length=400)


class ChannelIn(BaseModel):
    kind: str = Field(pattern="^(?:slack|teams|webhook)$")
    address: SecretStr = Field(max_length=2000)
    label: str = Field(default="", max_length=60)
    project: str | None = Field(default=None, max_length=200)
    when: str = Field(default="incidents", pattern="^(?:incidents|all)$")
    detail: bool = False
    allow_domain: bool = False


class KeyIn(BaseModel):
    key: SecretStr = Field(max_length=400)


def read_setup(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        value = connection.execute(
            text("select value from setup_state where key = :k"), {"k": ONBOARDING_KEY}
        ).scalar_one_or_none()
    return dict(value) if value else {"step": 1, "model_name": None, "completed": False}


def write_setup(engine: Engine, value: dict[str, Any]) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "insert into setup_state (key, value) values (:k, cast(:v as jsonb))"
                " on conflict (key) do update set value = excluded.value, updated_at = now()"
            ),
            {"k": ONBOARDING_KEY, "v": json.dumps(value)},
        )


def active_from_database(engine: Engine) -> dict[str, Any] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "select p.profile_id, p.model_name, p.digest, p.ollama_version, p.tokens_per_second,"
                " p.verified_at, p.family, p.licence, p.provider from active_model a join model_profiles p using (profile_id)"
            )
        ).first()
    if row is None:
        return None
    return {
        "profile_id": row[0],
        "name": row[1],
        "digest": row[2],
        "ollama_version": row[3],
        "tokens_per_second": row[4],
        "verified_at": row[5].isoformat() if row[5] else None,
        "family": row[6],
        "licence": row[7],
        "provider": row[8],
    }


@router.get("/setup/status")
def setup_status(engine: Engines, settings: Config) -> dict[str, Any]:
    completed = bool(read_setup(engine).get("completed"))
    return {
        "eval_locked": settings.locked,
        "offline": settings.offline,
        "needs_setup": not settings.locked and not completed,
        "needs_account": bool(settings.setup_token.get_secret_value()) and not has_accounts(engine),
    }


@router.get("/setup/state")
def get_setup_state(_: AdminRead, engine: Engines) -> dict[str, Any]:
    return read_setup(engine)


@router.put("/setup/state", dependencies=[Depends(require_admin), Depends(require_unlocked)])
def put_setup_state(body: SetupStateIn, engine: Engines) -> dict[str, Any]:
    state = {**read_setup(engine), "step": body.step, "model_name": body.model_name}
    write_setup(engine, state)
    return state


@router.post(
    "/setup/reviewer", status_code=201, dependencies=[Depends(require_admin), Depends(require_unlocked)]
)
def create_reviewer(body: ReviewerIn, engine: Engines) -> dict[str, str]:
    if not USERNAME.match(body.username):
        raise HTTPException(
            status_code=422, detail="use 3 to 40 lowercase letters, digits, dots, dashes or underscores"
        )
    with engine.begin() as connection:
        if connection.execute(
            text("select 1 from reviewers where username = :u"), {"u": body.username}
        ).first():
            raise HTTPException(status_code=409, detail="that username is taken")
        connection.execute(
            text(
                "insert into reviewers (reviewer_id, username, password_hash, role)"
                " values (:i, :u, :p, 'reviewer')"
            ),
            {
                "i": f"rv_{secrets.token_hex(6)}",
                "u": body.username,
                "p": hasher.hash(body.password),
            },
        )
    return {"username": body.username, "role": "reviewer"}


@router.post("/setup/complete", dependencies=[Depends(require_admin), Depends(require_unlocked)])
def complete_setup(engine: Engines, body: SetupCompleteIn | None = None) -> dict[str, Any]:
    rules_only = body is not None and body.rules_only
    if active_from_database(engine) is None and not rules_only:
        raise HTTPException(status_code=409, detail="activate a verified model first")
    state = {**read_setup(engine), "step": LAST_STEP, "completed": True, "rules_only": rules_only}
    write_setup(engine, state)
    return state


@router.get("/models/active")
def active_model(principal: Reader, engine: Engines, settings: Config) -> dict[str, Any]:
    if principal.role != "admin":
        with as_session(engine, principal.session_token).connect() as connection:
            if not connection.scalar(text("select tracer_workspace_member()")):
                raise HTTPException(status_code=403, detail="project membership required")
    if not settings.model.enabled:
        return {"locked": settings.locked, "offline": settings.offline, "active": None, "rules_only": True}
    if settings.locked:
        return {
            "locked": True,
            "offline": settings.offline,
            "active": {
                "profile_id": None,
                "name": settings.model.name,
                "digest": settings.model.digest,
                "ollama_version": None,
                "tokens_per_second": None,
                "verified_at": None,
                "family": None,
                "licence": None,
                "provider": "ollama",
            },
        }
    active = active_from_database(engine)
    chosen = active is None and bool(read_setup(engine).get("rules_only"))
    return {"locked": False, "offline": settings.offline, "active": active, "rules_only": chosen}


def client_of(request: Request) -> httpx.AsyncClient:
    client: httpx.AsyncClient = request.app.state.models_http
    return client


async def forward(request: Request, method: str, path: str, principal: Principal, **kwargs: Any) -> Response:
    try:
        upstream = await client_of(request).request(
            method, path, headers={"x-tracer-user": principal.username}, timeout=30, **kwargs
        )
    except httpx.HTTPError as error:
        raise HTTPException(status_code=503, detail=UNREACHABLE) from error
    return Response(upstream.content, upstream.status_code, media_type="application/json")


READ_ROUTES = (
    *("status", "hardware", "catalogue", "installed", "active", "downloads", "fit"),
    *("connections", "online", "servers", "agents", "network", "notifications"),
)


@router.get("/models/{path:path}")
async def read_models(path: str, request: Request, principal: AdminRead) -> Response:
    if path == "downloads/events" or path.endswith("/events"):
        return await stream_events(path, request, principal)
    if ".." in path or path.split("/")[0] not in (*READ_ROUTES, "verifications", "browse"):
        raise HTTPException(status_code=404, detail="unknown model route")
    if path.startswith("browse") and request.app.state.settings.offline:
        raise HTTPException(status_code=409, detail="browsing is disabled because the system is offline")
    return await forward(request, "GET", f"/{path}", principal, params=dict(request.query_params))


async def stream_events(path: str, request: Request, principal: Principal) -> Response:
    if not re.fullmatch(r"downloads/[a-f0-9]{12}/events", path):
        raise HTTPException(status_code=404, detail="unknown model route")
    client = client_of(request)

    async def relay() -> AsyncIterator[bytes]:
        try:
            async with client.stream(
                "GET",
                f"/{path}",
                headers={"x-tracer-user": principal.username},
                timeout=httpx.Timeout(10, read=None),
            ) as upstream:
                async for chunk in upstream.aiter_raw():
                    yield chunk
        except httpx.HTTPError:
            yield f"data: {json.dumps({'state': 'failed', 'error': UNREACHABLE})}\n\n".encode()

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={"cache-control": "no-store", "x-accel-buffering": "no"},
    )


Managed = [Depends(require_admin)]
Locked = [Depends(require_admin), Depends(require_unlocked)]
Remote = [Depends(require_admin), Depends(require_unlocked), Depends(require_online)]


def connection_path(connection_id: str, more: str = "") -> str:
    if not re.fullmatch(r"[a-z_]{3,20}", connection_id):
        raise HTTPException(status_code=404, detail="unknown connection")
    return f"/connections/{connection_id}{more}"


Admin = Annotated[Principal, Depends(require_admin)]


@router.post("/models/ollama/start", dependencies=Locked)
async def start_ollama(request: Request, principal: Admin) -> Response:
    return await forward(request, "POST", "/ollama/start", principal)


@router.put("/models/connections/{connection_id}", dependencies=Locked)
async def allow_connection(connection_id: str, body: AllowIn, request: Request, principal: Admin) -> Response:
    return await forward(request, "PUT", connection_path(connection_id), principal, json=body.model_dump())


@router.put("/models/connections/{connection_id}/key", dependencies=Locked)
async def save_connection_key(
    connection_id: str, body: KeyIn, request: Request, principal: Admin
) -> Response:
    held = {"key": body.key.get_secret_value()}
    return await forward(request, "PUT", connection_path(connection_id, "/key"), principal, json=held)


@router.delete("/models/connections/{connection_id}/key", dependencies=Locked)
async def forget_connection_key(connection_id: str, request: Request, principal: Admin) -> Response:
    return await forward(request, "DELETE", connection_path(connection_id, "/key"), principal)


@router.post("/models/servers", dependencies=Locked)
async def add_server(body: ServerIn, request: Request, principal: Admin) -> Response:
    held = body.model_dump(exclude={"key"}) | {"key": body.key.get_secret_value()}
    return await forward(request, "POST", "/servers", principal, json=held)


@router.delete("/models/servers/{server_id}", dependencies=Locked)
async def remove_server(server_id: str, request: Request, principal: Admin) -> Response:
    if not re.fullmatch(r"srv_[0-9a-f]{10}", server_id):
        raise HTTPException(status_code=404, detail="unknown model server")
    return await forward(request, "DELETE", f"/servers/{server_id}", principal)


@router.post("/models/network", dependencies=Locked)
async def allow_domain(body: DomainIn, request: Request, principal: Admin) -> Response:
    return await forward(request, "POST", "/network", principal, json=body.model_dump())


@router.delete("/models/network", dependencies=Locked)
async def stop_domain(
    domain: Annotated[str, Query(max_length=300)], request: Request, principal: Admin
) -> Response:
    return await forward(request, "DELETE", "/network", principal, params={"domain": domain})


def channel_path(channel_id: str, more: str = "") -> str:
    if not re.fullmatch(r"ntf_[0-9a-f]{12}", channel_id):
        raise HTTPException(status_code=404, detail="unknown notification channel")
    return f"/notifications/{channel_id}{more}"


@router.post("/models/notifications", dependencies=Managed)
async def add_channel(body: ChannelIn, request: Request, principal: Admin) -> Response:
    held = body.model_dump(exclude={"address"}) | {"address": body.address.get_secret_value()}
    return await forward(request, "POST", "/notifications", principal, json=held)


@router.post("/models/notifications/{channel_id}/test", dependencies=Managed)
async def test_channel(channel_id: str, request: Request, principal: Admin) -> Response:
    return await forward(request, "POST", channel_path(channel_id, "/test"), principal)


@router.delete("/models/notifications/{channel_id}", dependencies=Managed)
async def remove_channel(channel_id: str, request: Request, principal: Admin) -> Response:
    return await forward(request, "DELETE", channel_path(channel_id), principal)


@router.post("/models/downloads", dependencies=Remote)
async def start_download(
    body: NameIn, request: Request, principal: Annotated[Principal, Depends(require_admin)]
) -> Response:
    return await forward(
        request, "POST", "/downloads", principal, json=body.model_dump(exclude_defaults=True)
    )


@router.post("/models/downloads/{download_id}/cancel", dependencies=Locked)
async def cancel_download(
    download_id: str,
    request: Request,
    principal: Annotated[Principal, Depends(require_admin)],
) -> Response:
    if not re.fullmatch(r"[a-f0-9]{12}", download_id):
        raise HTTPException(status_code=404, detail="unknown download")
    return await forward(request, "POST", f"/downloads/{download_id}/cancel", principal)


@router.post("/models/verifications", dependencies=Locked)
async def start_verification(
    body: NameIn, request: Request, principal: Annotated[Principal, Depends(require_admin)]
) -> Response:
    return await forward(
        request, "POST", "/verifications", principal, json=body.model_dump(exclude_defaults=True)
    )


@router.post("/models/active", dependencies=Locked)
async def set_active(
    body: NameIn, request: Request, principal: Annotated[Principal, Depends(require_admin)]
) -> Response:
    return await forward(request, "POST", "/active", principal, json=body.model_dump(exclude_defaults=True))


@router.post("/models/installed/eject", dependencies=Locked)
async def eject_model(
    body: NameIn, request: Request, principal: Annotated[Principal, Depends(require_admin)]
) -> Response:
    return await forward(request, "POST", "/installed/eject", principal, json={"name": body.name})


@router.delete("/models/installed", dependencies=Locked)
async def delete_model(
    name: ModelName, request: Request, principal: Annotated[Principal, Depends(require_admin)]
) -> Response:
    return await forward(request, "DELETE", "/installed", principal, params={"name": name})
