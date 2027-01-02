import hashlib
import math
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Cookie, Depends, Header, HTTPException, Request
from itsdangerous import BadSignature, URLSafeSerializer
from sqlalchemy import Engine, text

from tracer.common.secret_files import secret_from_environment
from tracer.common.settings import AuthConfig, Settings
from tracer.common.timeutil import utcnow

SESSION_COOKIE = "tracer_session"
DEFAULT_PASSWORD = "change-me-now"
SECRETS = ("session_secret", "webhook_secret", "gateway_token", "internal_token")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
BOOTSTRAP = (("TRACER_DEMO_REVIEWER", "reviewer"), ("TRACER_ADMIN", "admin"))
SEEN_EVERY_S = 30
IP_FACTOR = 4
hasher = PasswordHasher()


class UnsafeDefaults(RuntimeError):
    pass


@dataclass(frozen=True)
class Principal:
    reviewer_id: str
    username: str
    role: str
    csrf_secret: str
    default_password: bool = False
    federated: bool = False
    session_token: str = field(default="", repr=False, compare=False)


class LoginLimiter:
    """Counts failed sign-ins in the database, so that every copy of the API keeps the same limit."""

    def __init__(self, engine: Engine, config: AuthConfig) -> None:
        self.engine = engine
        self.limits = {"user": config.login_attempts, "ip": config.login_attempts * IP_FACTOR}
        self.window = config.login_window_s

    def wait_s(self, *keys: str) -> int:
        """Seconds until the next attempt is allowed: when the oldest failure that counts is forgotten."""
        query = text(
            "select extract(epoch from at - clock_timestamp()) + :window from login_failures"
            " where key_hash = :key and at > clock_timestamp() - make_interval(secs => :window)"
            " order by at desc offset :limit limit 1"
        )
        with self.engine.connect() as connection:
            waits = [
                connection.scalar(
                    query,
                    {
                        "key": token_digest(key),
                        "window": self.window,
                        "limit": self.limits[key.split(":", 1)[0]] - 1,
                    },
                )
                for key in keys
            ]
        return math.ceil(max([0.0, *(float(w) for w in waits if w is not None)]))

    def fail(self, *keys: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text("delete from login_failures where at < clock_timestamp() - make_interval(secs => :w)"),
                {"w": self.window},
            )
            connection.execute(
                text("insert into login_failures (key_hash) values (:key)"),
                [{"key": token_digest(key)} for key in keys],
            )

    def clear(self, *keys: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text("delete from login_failures where key_hash = any(:keys)"),
                {"keys": [token_digest(key) for key in keys]},
            )


def is_loopback(host: str | None) -> bool:
    return (host or "").strip("[]").lower() in LOOPBACK or (host or "").startswith("127.")


def bootstrap_accounts() -> list[tuple[str, str, str]]:
    accounts = []
    for variable, role in BOOTSTRAP:
        value = secret_from_environment(variable)
        if ":" in value:
            username, password = value.split(":", 1)
            accounts.append((username, password, role))
    return accounts


def uses_default_password(engine: Engine, username: str) -> bool:
    with engine.connect() as connection:
        row = connection.execute(
            text("select password_hash from reviewers where username = :u"), {"u": username}
        ).first()
    if row is None:
        return False
    try:
        return hasher.verify(row[0], DEFAULT_PASSWORD)
    except (VerificationError, InvalidHashError):
        return False


def bootstrap(engine: Engine, settings: Settings) -> set[str]:
    accounts = bootstrap_accounts()
    for username, password, role in accounts:
        ensure_reviewer(engine, username, password, role)
    defaults = {username for username, _, _ in accounts if uses_default_password(engine, username)}
    production = settings.deployment == "production"
    if defaults and (production or not is_loopback(settings.auth.bind)):
        raise UnsafeDefaults(
            f"refusing to start: {', '.join(sorted(defaults))} still use the default password"
            f" and the API is reachable on {settings.auth.bind}; set new passwords or bind to 127.0.0.1"
        )
    built_in = [
        name
        for name in SECRETS
        if getattr(settings, name).get_secret_value()
        == type(settings).model_fields[name].get_default().get_secret_value()
    ]
    if built_in and not production and not is_loopback(settings.auth.bind):
        raise UnsafeDefaults(
            f"refusing to start: {', '.join(built_in)} still use the built-in development value"
            f" and the API is reachable on {settings.auth.bind}; set new secrets or bind to 127.0.0.1"
        )
    if production:
        with engine.connect() as connection:
            enforced = connection.scalar(text("select tracer_enforced()"))
        if not enforced:
            raise UnsafeDefaults(
                "refusing to start: project access is not enforced; apply an access map with"
                " python -m tracer.db.tenant_access"
            )
    return defaults


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_limiter(request: Request) -> LoginLimiter:
    limiter: LoginLimiter = request.app.state.limiter
    return limiter


def get_engine(request: Request) -> Engine:
    engine: Engine = request.app.state.engine
    return engine


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_serializer(settings: Settings) -> URLSafeSerializer:
    return URLSafeSerializer(settings.accepted("session_secret")[::-1], salt="csrf")


def issue_csrf(settings: Settings, principal: Principal) -> str:
    return csrf_serializer(settings).dumps(principal.csrf_secret)


def ensure_reviewer(engine: Engine, username: str, password: str, role: str = "reviewer") -> None:
    with engine.begin() as connection:
        exists = connection.execute(
            text("select 1 from reviewers where username = :u"), {"u": username}
        ).first()
        if exists is None:
            connection.execute(
                text(
                    "insert into reviewers (reviewer_id, username, password_hash, role) values (:i, :u, :p, :r)"
                ),
                {"i": f"rv_{secrets.token_hex(6)}", "u": username, "p": hasher.hash(password), "r": role},
            )


def has_accounts(engine: Engine) -> bool:
    with engine.connect() as connection:
        return connection.execute(text("select 1 from reviewers limit 1")).first() is not None


def create_first_admin(engine: Engine, username: str, password: str) -> bool:
    with engine.begin() as connection:
        connection.execute(text("select pg_advisory_xact_lock(7270118)"))
        created = connection.execute(
            text(
                "insert into reviewers (reviewer_id, username, password_hash, role)"
                " select :i, :u, :p, 'admin' where not exists (select 1 from reviewers)"
            ),
            {"i": f"rv_{secrets.token_hex(6)}", "u": username, "p": hasher.hash(password)},
        )
    return bool(created.rowcount)


def authenticate(engine: Engine, username: str, password: str) -> Principal | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "select reviewer_id, password_hash, role from reviewers"
                " where username = :u and disabled_at is null"
            ),
            {"u": username},
        ).first()
    if row is None:
        return None
    try:
        hasher.verify(row[1], password)
    except (VerificationError, InvalidHashError):
        return None
    return Principal(row[0], username, row[2], "")


def open_session(
    engine: Engine, principal: Principal, hours: int, default_password: bool
) -> tuple[str, Principal]:
    token = secrets.token_urlsafe(32)
    csrf_secret = secrets.token_urlsafe(16)
    with engine.begin() as connection:
        connection.execute(
            text(
                "insert into sessions (token_hash, reviewer_id, csrf_secret, expires_at, default_password)"
                " values (:t, :r, :c, :e, :d)"
            ),
            {
                "t": token_digest(token),
                "r": principal.reviewer_id,
                "c": csrf_secret,
                "e": utcnow() + timedelta(hours=hours),
                "d": default_password,
            },
        )
    return token, Principal(
        principal.reviewer_id, principal.username, principal.role, csrf_secret, default_password
    )


def current_principal(
    engine: Annotated[Engine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_settings_dep)],
    session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
) -> Principal:
    if not session:
        raise HTTPException(status_code=401, detail="authentication required")
    digest = token_digest(session)
    with engine.begin() as connection:
        row = connection.execute(
            text(
                "select r.reviewer_id, r.username, r.role, s.csrf_secret, s.default_password,"
                " s.last_seen_at < now() - make_interval(secs => :every),"
                " exists (select 1 from identities i where i.reviewer_id = r.reviewer_id) from sessions s"
                " join reviewers r using (reviewer_id) where s.token_hash = :t and s.expires_at > now()"
                " and s.label is null"
                " and r.disabled_at is null"
                " and s.last_seen_at > now() - make_interval(mins => :idle)"
            ),
            {"t": digest, "idle": settings.auth.idle_minutes, "every": SEEN_EVERY_S},
        ).first()
        if row is None:
            connection.execute(
                text("delete from sessions where token_hash = :t and label is null"), {"t": digest}
            )
        elif row[5]:
            connection.execute(
                text("update sessions set last_seen_at = now() where token_hash = :t"), {"t": digest}
            )
    if row is None:
        raise HTTPException(status_code=401, detail="session expired")
    return Principal(row[0], row[1], row[2], row[3], row[4], row[6], session)


def require_csrf(
    settings: Annotated[Settings, Depends(get_settings_dep)],
    principal: Annotated[Principal, Depends(current_principal)],
    x_csrf_token: Annotated[str | None, Header()] = None,
) -> Principal:
    if not x_csrf_token:
        raise HTTPException(status_code=403, detail="csrf token required")
    try:
        supplied = csrf_serializer(settings).loads(x_csrf_token)
    except BadSignature as error:
        raise HTTPException(status_code=403, detail="csrf token invalid") from error
    if not secrets.compare_digest(str(supplied), principal.csrf_secret):
        raise HTTPException(status_code=403, detail="csrf token invalid")
    return principal


def require_reviewer(principal: Annotated[Principal, Depends(require_csrf)]) -> Principal:
    if principal.role != "reviewer":
        raise HTTPException(status_code=403, detail="reviewer role required")
    return principal


def require_admin(principal: Annotated[Principal, Depends(require_csrf)]) -> Principal:
    if principal.role != "admin":
        raise HTTPException(status_code=403, detail="admin role required")
    return principal


def require_admin_reader(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
    if principal.role != "admin":
        raise HTTPException(status_code=403, detail="admin role required")
    return principal


def require_unlocked(settings: Annotated[Settings, Depends(get_settings_dep)]) -> None:
    if settings.locked:
        raise HTTPException(status_code=423, detail="locked for evaluation")


def require_online(settings: Annotated[Settings, Depends(get_settings_dep)]) -> None:
    if settings.offline:
        raise HTTPException(status_code=409, detail="downloads are disabled because the system is offline")


def require_run_access(principal: Annotated[Principal, Depends(require_csrf)]) -> Principal:
    if principal.role not in {"reviewer", "evaluator", "admin"}:
        raise HTTPException(status_code=403, detail="not permitted")
    return principal
