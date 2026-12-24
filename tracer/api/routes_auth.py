from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import Engine, text

from tracer.api.deps import (
    DEFAULT_PASSWORD,
    SESSION_COOKIE,
    LoginLimiter,
    Principal,
    authenticate,
    bootstrap_accounts,
    current_principal,
    get_engine,
    get_limiter,
    get_settings_dep,
    hasher,
    is_loopback,
    issue_csrf,
    open_session,
    require_admin,
    require_csrf,
    token_digest,
)
from tracer.api.schemas import LoginIn, LoginInfo, PasswordIn, ResetIn, SessionOut
from tracer.common.settings import Settings

router = APIRouter()
Engines = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings_dep)]
Limiter = Annotated[LoginLimiter, Depends(get_limiter)]
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(require_csrf)]
Admin = Annotated[Principal, Depends(require_admin)]
MIN_LENGTH = 10


def session_out(request: Request, settings: Settings, principal: Principal) -> SessionOut:
    defaults: set[str] = request.app.state.default_accounts
    return SessionOut(
        username=principal.username,
        role=principal.role,
        csrf_token=issue_csrf(settings, principal),
        default_password=principal.default_password,
        default_accounts=sorted(defaults) if principal.role == "admin" else [],
        idle_minutes=settings.auth.idle_minutes,
    )


def client_key(request: Request) -> str:
    return f"ip:{request.client.host if request.client else 'unknown'}"


def check_new_password(username: str, current: str | None, new: str) -> None:
    problem = (
        f"use at least {MIN_LENGTH} characters"
        if len(new) < MIN_LENGTH
        else "choose a password other than the default"
        if new == DEFAULT_PASSWORD
        else "the new password must differ from the current one"
        if new == current
        else "the password must not contain the username"
        if username.lower() in new.lower()
        else None
    )
    if problem:
        raise HTTPException(status_code=422, detail=problem)


def set_password(engine: Engine, reviewer_id: str, password: str, keep_token: str | None) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("update reviewers set password_hash = :p where reviewer_id = :r"),
            {"p": hasher.hash(password), "r": reviewer_id},
        )
        connection.execute(
            text("delete from sessions where reviewer_id = :r and token_hash <> :t"),
            {"r": reviewer_id, "t": token_digest(keep_token) if keep_token else ""},
        )
        connection.execute(
            text("update sessions set default_password = false where reviewer_id = :r"), {"r": reviewer_id}
        )


@router.get("/auth/login")
def login_info(request: Request, settings: Config) -> LoginInfo:
    local = is_loopback(settings.auth.bind) and is_loopback(request.client.host if request.client else None)
    demo = next((a for a in bootstrap_accounts() if a[2] == "reviewer"), None)
    hint = None
    if settings.auth.demo_mode and local and demo:
        password = demo[1] if demo[1] == DEFAULT_PASSWORD else "the password set in .env"
        hint = f"Demo reviewer: {demo[0]} / {password}"
    return LoginInfo(mode="local", demo_hint=hint)


@router.post("/auth/login")
def login(
    body: LoginIn, request: Request, response: Response, engine: Engines, settings: Config, limiter: Limiter
) -> SessionOut:
    keys = (f"user:{body.username.lower()}", client_key(request))
    wait = limiter.wait_s(*keys)
    if wait:
        raise HTTPException(
            status_code=429,
            detail="too many failed sign-in attempts; try again later",
            headers={"Retry-After": str(wait)},
        )
    principal = authenticate(engine, body.username, body.password)
    if principal is None:
        limiter.fail(*keys)
        raise HTTPException(status_code=401, detail="invalid credentials")
    limiter.clear(*keys)
    token, session = open_session(
        engine, principal, settings.auth.session_hours, body.password == DEFAULT_PASSWORD
    )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=settings.secure_cookies,
        max_age=settings.auth.session_hours * 3600,
        path="/",
    )
    return session_out(request, settings, session)


@router.get("/auth/me")
def me(request: Request, principal: Reader, settings: Config) -> SessionOut:
    return session_out(request, settings, principal)


@router.post("/auth/logout")
def logout(response: Response, request: Request, engine: Engines, principal: Writer) -> dict[str, str]:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with engine.begin() as connection:
            connection.execute(text("delete from sessions where token_hash = :t"), {"t": token_digest(token)})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"status": "logged_out"}


@router.post("/auth/password")
def change_password(
    body: PasswordIn, request: Request, engine: Engines, settings: Config, limiter: Limiter, principal: Writer
) -> SessionOut:
    keys = (f"user:{principal.username.lower()}", client_key(request))
    if limiter.wait_s(*keys):
        raise HTTPException(status_code=429, detail="too many failed attempts; try again later")
    if authenticate(engine, principal.username, body.current_password) is None:
        limiter.fail(*keys)
        raise HTTPException(status_code=403, detail="the current password is wrong")
    check_new_password(principal.username, body.current_password, body.new_password)
    set_password(engine, principal.reviewer_id, body.new_password, request.cookies.get(SESSION_COOKIE))
    request.app.state.default_accounts.discard(principal.username)
    return session_out(
        request,
        settings,
        Principal(principal.reviewer_id, principal.username, principal.role, principal.csrf_secret),
    )


@router.post("/admin/accounts/{username}/password")
def reset_password(
    username: str, body: ResetIn, request: Request, engine: Engines, admin: Admin
) -> dict[str, str]:
    with engine.connect() as connection:
        row = connection.execute(
            text("select reviewer_id from reviewers where username = :u"), {"u": username}
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="no such account")
    if username == admin.username:
        raise HTTPException(status_code=409, detail="change your own password with your current password")
    check_new_password(username, None, body.new_password)
    set_password(engine, row[0], body.new_password, None)
    request.app.state.default_accounts.discard(username)
    return {"status": "password_set", "username": username}
