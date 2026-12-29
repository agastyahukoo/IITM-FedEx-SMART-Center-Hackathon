import hmac
import re
import secrets
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import Engine, text

from tracer.api.deps import (
    DEFAULT_PASSWORD,
    SESSION_COOKIE,
    USERNAME,
    LoginLimiter,
    Principal,
    authenticate,
    bootstrap_accounts,
    create_first_admin,
    current_principal,
    get_engine,
    get_limiter,
    get_settings_dep,
    hasher,
    is_loopback,
    issue_csrf,
    open_session,
    require_admin,
    require_admin_reader,
    require_csrf,
    token_digest,
)
from tracer.api.oidc import OidcClient, ProviderUnavailable, SignInRejected
from tracer.api.schemas import AccountOut, FirstAccountIn, LoginIn, LoginInfo, PasswordIn, ResetIn, SessionOut
from tracer.common.logging import get_logger
from tracer.common.settings import Settings
from tracer.common.timeutil import utcnow
from tracer.db.accounts import (
    AccountConflict,
    by_identity,
    by_username,
    create_federated,
    find_accounts,
    record_event,
    set_active,
    suggested_username,
)

router = APIRouter()
Engines = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings_dep)]
Limiter = Annotated[LoginLimiter, Depends(get_limiter)]
Reader = Annotated[Principal, Depends(current_principal)]
Writer = Annotated[Principal, Depends(require_csrf)]
Admin = Annotated[Principal, Depends(require_admin)]
AdminRead = Annotated[Principal, Depends(require_admin_reader)]
MIN_LENGTH = 10
SSO_COOKIE = "tracer_sso"
SSO_PATH = "/api/v1/auth/sso"
RETURN_COOKIE = "tracer_return"
INCIDENT = re.compile(r"[A-Za-z0-9_-]{1,64}")
log = get_logger("api.auth")


def session_out(request: Request, settings: Settings, principal: Principal) -> SessionOut:
    defaults: set[str] = request.app.state.default_accounts
    return SessionOut(
        username=principal.username,
        role=principal.role,
        csrf_token=issue_csrf(settings, principal),
        default_password=principal.default_password,
        default_accounts=sorted(defaults) if principal.role == "admin" else [],
        idle_minutes=settings.auth.idle_minutes,
        federated=principal.federated,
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
    federated, password_form = settings.oidc.enabled, settings.auth.local_login != "off"
    return LoginInfo(
        mode="both" if federated and password_form else "sso" if federated else "local",
        demo_hint=hint,
        sso_label=settings.oidc.label if federated else None,
    )


@router.post("/auth/login")
def login(
    body: LoginIn, request: Request, response: Response, engine: Engines, settings: Config, limiter: Limiter
) -> SessionOut:
    if settings.auth.local_login == "off":
        raise HTTPException(status_code=403, detail="password sign-in is turned off")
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
    if settings.auth.local_login == "admin" and principal.role != "admin":
        raise HTTPException(status_code=403, detail="use single sign-on for this account")
    token, session = open_session(
        engine, principal, settings.auth.session_hours, body.password == DEFAULT_PASSWORD
    )
    set_session_cookie(response, settings, token)
    return session_out(request, settings, session)


@router.post("/setup/account", status_code=201)
def create_first_account(
    body: FirstAccountIn, request: Request, response: Response, engine: Engines, settings: Config
) -> SessionOut:
    expected = settings.setup_token.get_secret_value()
    local = is_loopback(settings.auth.bind) and is_loopback(request.client.host if request.client else None)
    if not expected or not local or not hmac.compare_digest(body.token.encode(), expected.encode()):
        raise HTTPException(status_code=404, detail="this address cannot create the first account")
    if not USERNAME.match(body.username):
        raise HTTPException(
            status_code=422, detail="use 3 to 40 lowercase letters, digits, dots, dashes or underscores"
        )
    check_new_password(body.username, None, body.password)
    if not create_first_admin(engine, body.username, body.password):
        raise HTTPException(status_code=409, detail="an account already exists; sign in with it")
    principal = authenticate(engine, body.username, body.password)
    if principal is None:
        raise HTTPException(status_code=500, detail="the account could not be opened")
    token, session = open_session(engine, principal, settings.auth.session_hours, False)
    set_session_cookie(response, settings, token)
    return session_out(request, settings, session)


def set_session_cookie(response: Response, settings: Settings, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=settings.secure_cookies,
        max_age=settings.auth.session_hours * 3600,
        path="/",
    )


def sso_client(request: Request) -> OidcClient:
    client: OidcClient | None = request.app.state.oidc
    if client is None:
        raise HTTPException(status_code=404, detail="single sign-on is not configured")
    return client


def back_to_sign_in(reason: str) -> RedirectResponse:
    response = RedirectResponse(f"/#/sign-in/{reason}", status_code=303)
    response.delete_cookie(SSO_COOKIE, path=SSO_PATH)
    return response


@router.get("/auth/sso/start")
def sso_start(
    request: Request, engine: Engines, settings: Config, limiter: Limiter, incident: str = ""
) -> RedirectResponse:
    client = sso_client(request)
    if limiter.wait_s(client_key(request)):
        return back_to_sign_in("wait")
    try:
        challenge = client.begin()
    except ProviderUnavailable as error:
        log.warning("sso_unavailable", reason=str(error))
        return back_to_sign_in("unavailable")
    browser = secrets.token_urlsafe(24)
    with engine.begin() as connection:
        connection.execute(text("delete from sign_ins where expires_at < now()"))
        connection.execute(
            text(
                "insert into sign_ins (state_hash, browser_hash, nonce, code_verifier, expires_at)"
                " values (:s, :b, :n, :v, :e)"
            ),
            {
                "s": token_digest(challenge.state),
                "b": token_digest(browser),
                "n": challenge.nonce,
                "v": challenge.code_verifier,
                "e": utcnow() + timedelta(seconds=settings.oidc.login_ttl_s),
            },
        )
    response = RedirectResponse(challenge.url, status_code=303)
    response.set_cookie(
        SSO_COOKIE,
        browser,
        httponly=True,
        samesite="lax",
        secure=settings.secure_cookies,
        max_age=settings.oidc.login_ttl_s,
        path=SSO_PATH,
    )
    if INCIDENT.fullmatch(incident):
        response.set_cookie(
            RETURN_COOKIE,
            incident,
            httponly=True,
            samesite="lax",
            secure=settings.secure_cookies,
            max_age=settings.oidc.login_ttl_s,
            path=SSO_PATH,
        )
    else:
        response.delete_cookie(RETURN_COOKIE, path=SSO_PATH)
    return response


@router.get("/auth/sso/callback")
def sso_callback(
    request: Request,
    engine: Engines,
    settings: Config,
    limiter: Limiter,
    state: Annotated[str, Query(max_length=200)] = "",
    code: Annotated[str, Query(max_length=4096)] = "",
    iss: Annotated[str | None, Query(max_length=1000)] = None,
    browser: Annotated[str | None, Cookie(alias=SSO_COOKIE)] = None,
    incident: Annotated[str, Cookie(alias=RETURN_COOKIE)] = "",
) -> RedirectResponse:
    client = sso_client(request)
    with engine.begin() as connection:
        pending = connection.execute(
            text(
                "delete from sign_ins where state_hash = :s and browser_hash = :b"
                " returning nonce, code_verifier, expires_at > now()"
            ),
            {"s": token_digest(state), "b": token_digest(browser or "")},
        ).first()
    if pending is None or not pending[2]:
        limiter.fail(client_key(request))
        return back_to_sign_in("expired")
    if not code:
        return back_to_sign_in("refused")
    try:
        claims = client.complete(code, pending[0], pending[1], iss)
    except SignInRejected as error:
        limiter.fail(client_key(request))
        log.warning("sso_rejected", reason=str(error))
        return back_to_sign_in("refused")
    except ProviderUnavailable as error:
        log.warning("sso_unavailable", reason=str(error))
        return back_to_sign_in("unavailable")
    issuer, subject = settings.oidc.issuer, claims["sub"]
    with engine.begin() as connection:
        account = by_identity(connection, issuer, subject)
        if account is None:
            if settings.oidc.provisioned_only or not connection.scalar(text("select tracer_enforced()")):
                return back_to_sign_in("unknown")
            name = suggested_username(claims.get("preferred_username"), subject)
            if by_username(connection, name):
                name = suggested_username(None, subject)
            try:
                account = create_federated(connection, issuer, subject, name, "sso")
            except AccountConflict:
                return back_to_sign_in("unavailable")
        if not account.active:
            return back_to_sign_in("disabled")
        connection.execute(
            text("update identities set last_login_at = now() where issuer = :i and subject = :s"),
            {"i": issuer, "s": subject},
        )
        record_event(connection, "sso", "signed_in", account.reviewer_id)
    token, _ = open_session(
        engine,
        Principal(account.reviewer_id, account.username, account.role, "", federated=True),
        settings.auth.session_hours,
        False,
    )
    target = f"/#/incidents/{incident}" if INCIDENT.fullmatch(incident) else "/"
    response = RedirectResponse(target, status_code=303)
    response.delete_cookie(SSO_COOKIE, path=SSO_PATH)
    response.delete_cookie(RETURN_COOKIE, path=SSO_PATH)
    set_session_cookie(response, settings, token)
    return response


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
            text(
                "select r.reviewer_id, i.subject is not null from reviewers r"
                " left join identities i using (reviewer_id) where r.username = :u"
            ),
            {"u": username},
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="no such account")
    if row[1]:
        raise HTTPException(status_code=409, detail="this account signs in through single sign-on")
    if username == admin.username:
        raise HTTPException(status_code=409, detail="change your own password with your current password")
    check_new_password(username, None, body.new_password)
    set_password(engine, row[0], body.new_password, None)
    request.app.state.default_accounts.discard(username)
    return {"status": "password_set", "username": username}


@router.get("/admin/accounts")
def list_accounts(engine: Engines, _: AdminRead) -> list[AccountOut]:
    with engine.connect() as connection:
        found = find_accounts(connection)
    return [
        AccountOut(username=a.username, role=a.role, active=a.active, federated=a.subject is not None)
        for a in found
    ]


def change_access(engine: Engine, admin: Principal, username: str, active: bool) -> dict[str, str]:
    if username == admin.username:
        raise HTTPException(status_code=409, detail="another administrator must change your access")
    with engine.begin() as connection:
        account = by_username(connection, username)
        if account is None:
            raise HTTPException(status_code=404, detail="no such account")
        set_active(connection, account.reviewer_id, active, f"admin:{admin.reviewer_id}")
    return {"username": username, "status": "enabled" if active else "disabled"}


@router.post("/admin/accounts/{username}/disable")
def disable_account(username: str, engine: Engines, admin: Admin) -> dict[str, str]:
    return change_access(engine, admin, username, False)


@router.post("/admin/accounts/{username}/enable")
def enable_account(username: str, engine: Engines, admin: Admin) -> dict[str, str]:
    return change_access(engine, admin, username, True)
