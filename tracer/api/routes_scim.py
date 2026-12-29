import hmac
import re
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine

from tracer.api.deps import get_engine, get_settings_dep
from tracer.common.settings import Settings
from tracer.db.accounts import (
    Account,
    AccountConflict,
    by_id,
    by_identity,
    by_username,
    create_federated,
    find_accounts,
    rename,
    set_active,
)

USER = "urn:ietf:params:scim:schemas:core:2.0:User"
LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
ERROR = "urn:ietf:params:scim:api:messages:2.0:Error"
MEDIA = "application/scim+json"
MAX_PAGE = 200
FILTER = re.compile(r'(?i)^\s*(userName|externalId)\s+eq\s+"((?:[^"\\]|\\.){1,255})"\s*$')
ACTOR = "scim"


class ScimProblem(Exception):
    def __init__(self, status: int, detail: str, kind: str | None = None) -> None:
        super().__init__(detail)
        self.status, self.detail, self.kind = status, detail, kind


def problem_response(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ScimProblem)
    body = {"schemas": [ERROR], "status": str(error.status), "detail": error.detail}
    if error.kind:
        body["scimType"] = error.kind
    return JSONResponse(body, status_code=error.status, media_type=MEDIA)


class UserIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    userName: str = Field(min_length=3, max_length=100)
    externalId: str = Field(min_length=1, max_length=255)
    active: bool = True


def authorise(
    settings: Annotated[Settings, Depends(get_settings_dep)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    token = settings.scim_token.get_secret_value()
    if not token or not settings.oidc.enabled:
        raise ScimProblem(404, "account provisioning is not configured")
    if not hmac.compare_digest((authorization or "").encode(), f"Bearer {token}".encode()):
        raise ScimProblem(401, "the provisioning token was not accepted")


router = APIRouter(prefix="/scim/v2", dependencies=[Depends(authorise)])
Engines = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings_dep)]


def resource(settings: Settings, account: Account) -> dict[str, Any]:
    location = f"{settings.auth.public_url.rstrip('/')}/scim/v2/Users/{quote(account.reviewer_id)}"
    return {
        "schemas": [USER],
        "id": account.reviewer_id,
        "externalId": account.subject,
        "userName": account.username,
        "active": account.active,
        "meta": {
            "resourceType": "User",
            "location": location,
            "created": account.created_at.isoformat() if account.created_at else None,
        },
    }


def answer(content: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(content, status_code=status, media_type=MEDIA)


async def body_of(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > 65536:
        raise ScimProblem(413, "the request is too large")
    try:
        body = await request.json()
    except ValueError as error:
        raise ScimProblem(400, "the request is not valid JSON", "invalidSyntax") from error
    if not isinstance(body, dict):
        raise ScimProblem(400, "the request must be an object", "invalidSyntax")
    return body


Body = Annotated[dict[str, Any], Depends(body_of)]


def user_of(body: dict[str, Any]) -> UserIn:
    try:
        user = UserIn.model_validate(body)
    except ValidationError as error:
        names = sorted({str(e["loc"][0]) for e in error.errors() if e["loc"]})
        raise ScimProblem(400, f"missing or invalid {', '.join(names)}", "invalidValue") from error
    user.userName = user.userName.strip().lower()
    return user


def held(engine_connection: Any, settings: Settings, reviewer_id: str) -> Account:
    account = by_id(engine_connection, reviewer_id)
    if account is None or account.issuer != settings.oidc.issuer:
        raise ScimProblem(404, "no such user")
    return account


@router.get("/ServiceProviderConfig")
def service_provider() -> JSONResponse:
    off = {"supported": False}
    return answer(
        {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
            "patch": {"supported": True},
            "bulk": {**off, "maxOperations": 0, "maxPayloadSize": 0},
            "filter": {"supported": True, "maxResults": MAX_PAGE},
            "changePassword": off,
            "sort": off,
            "etag": off,
            "authenticationSchemes": [
                {"type": "oauthbearertoken", "name": "Bearer token", "description": "Provisioning token"}
            ],
        }
    )


@router.get("/ResourceTypes")
def resource_types() -> JSONResponse:
    kind = {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"],
        "id": "User",
        "name": "User",
        "endpoint": "/Users",
        "schema": USER,
    }
    return answer({"schemas": [LIST], "totalResults": 1, "Resources": [kind]})


@router.get("/Schemas")
def schemas() -> JSONResponse:
    def attribute(name: str, kind: str, unique: str = "none", mutable: str = "readWrite") -> dict[str, Any]:
        return {
            "name": name,
            "type": kind,
            "multiValued": False,
            "required": name != "active",
            "caseExact": name == "externalId",
            "mutability": mutable,
            "returned": "default",
            "uniqueness": unique,
        }

    user = {
        "id": USER,
        "name": "User",
        "attributes": [
            attribute("userName", "string", "server"),
            attribute("externalId", "string", "server", "immutable"),
            attribute("active", "boolean"),
        ],
    }
    return answer({"schemas": [LIST], "totalResults": 1, "Resources": [user]})


@router.get("/Users")
def list_users(
    engine: Engines,
    settings: Config,
    filter: Annotated[str | None, Query(max_length=600)] = None,
    startIndex: int = 1,
    count: int = 100,
) -> JSONResponse:
    start, size = max(1, startIndex), min(max(0, count), MAX_PAGE)
    with engine.connect() as connection:
        if filter is None:
            found = find_accounts(connection, "where i.issuer = :issuer", issuer=settings.oidc.issuer)
        else:
            match = FILTER.match(filter)
            if match is None:
                raise ScimProblem(400, "filter by userName or externalId with eq", "invalidFilter")
            value = re.sub(r"\\(.)", r"\1", match[2])
            one = (
                by_username(connection, value.lower())
                if match[1].lower() == "username"
                else by_identity(connection, settings.oidc.issuer, value)
            )
            found = [one] if one and one.issuer == settings.oidc.issuer else []
    page = found[start - 1 : start - 1 + size]
    return answer(
        {
            "schemas": [LIST],
            "totalResults": len(found),
            "startIndex": start,
            "itemsPerPage": len(page),
            "Resources": [resource(settings, a) for a in page],
        }
    )


@router.post("/Users")
def create_user(body: Body, engine: Engines, settings: Config) -> JSONResponse:
    user = user_of(body)
    try:
        with engine.begin() as connection:
            account = create_federated(
                connection, settings.oidc.issuer, user.externalId, user.userName, ACTOR, user.active
            )
    except AccountConflict as error:
        raise ScimProblem(409, str(error), "uniqueness") from error
    except ValueError as error:
        raise ScimProblem(400, str(error), "invalidValue") from error
    return answer(resource(settings, account), 201)


@router.get("/Users/{reviewer_id}")
def read_user(reviewer_id: str, engine: Engines, settings: Config) -> JSONResponse:
    with engine.connect() as connection:
        return answer(resource(settings, held(connection, settings, reviewer_id)))


def changed(engine: Engine, settings: Settings, reviewer_id: str, wanted: dict[str, Any]) -> JSONResponse:
    try:
        with engine.begin() as connection:
            account = held(connection, settings, reviewer_id)
            if wanted.get("externalId", account.subject) != account.subject:
                raise ScimProblem(400, "externalId identifies the person and cannot change", "mutability")
            if "userName" in wanted:
                rename(connection, account, wanted["userName"], ACTOR)
            if "active" in wanted:
                set_active(connection, reviewer_id, wanted["active"], ACTOR)
            return answer(resource(settings, held(connection, settings, reviewer_id)))
    except AccountConflict as error:
        raise ScimProblem(409, str(error), "uniqueness") from error
    except ValueError as error:
        raise ScimProblem(400, str(error), "invalidValue") from error


@router.put("/Users/{reviewer_id}")
def replace_user(reviewer_id: str, body: Body, engine: Engines, settings: Config) -> JSONResponse:
    return changed(engine, settings, reviewer_id, user_of(body).model_dump())


def patched(body: dict[str, Any]) -> dict[str, Any]:
    operations = body.get("Operations")
    if PATCH not in (body.get("schemas") or []) or not isinstance(operations, list) or not operations:
        raise ScimProblem(400, "send a PatchOp with at least one operation", "invalidSyntax")
    names = {"active": "active", "username": "userName", "externalid": "externalId"}
    wanted: dict[str, Any] = {}
    for operation in operations:
        if not isinstance(operation, dict) or str(operation.get("op", "")).lower() not in {"add", "replace"}:
            raise ScimProblem(400, "only add and replace are supported", "invalidSyntax")
        path, value = operation.get("path"), operation.get("value")
        pairs = {path: value} if path else value
        if not isinstance(pairs, dict):
            raise ScimProblem(400, "the operation has no usable value", "invalidValue")
        for name, item in pairs.items():
            field = names.get(str(name).removeprefix(f"{USER}:").lower())
            if field is None:
                continue
            if field == "active":
                item = {"true": True, "false": False}.get(str(item).lower())
            elif field == "userName" and isinstance(item, str):
                item = item.strip().lower()
            if not isinstance(item, bool if field == "active" else str):
                raise ScimProblem(400, f"{field} has an invalid value", "invalidValue")
            wanted[field] = item
    return wanted


@router.patch("/Users/{reviewer_id}")
def patch_user(reviewer_id: str, body: Body, engine: Engines, settings: Config) -> JSONResponse:
    return changed(engine, settings, reviewer_id, patched(body))


@router.delete("/Users/{reviewer_id}", status_code=204)
def deactivate_user(reviewer_id: str, engine: Engines, settings: Config) -> Response:
    changed(engine, settings, reviewer_id, {"active": False})
    return Response(status_code=204)


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def unsupported(path: str) -> None:
    raise ScimProblem(404, "this resource is not supported")
