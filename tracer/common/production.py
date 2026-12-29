from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from tracer.common.secret_files import secret_from_environment
from tracer.common.settings import Settings

Service = Literal["api", "worker", "gateway", "models"]
ROLES = {"api": "app_api", "worker": "app_worker", "gateway": "app_gateway", "models": "app_models"}
DATABASES = {"api": "api_url", "worker": "worker_url", "gateway": "gateway_url", "models": "models_url"}
SECRETS = {
    "api": ("session_secret", "webhook_secret", "internal_token"),
    "worker": ("gateway_token",),
    "gateway": ("gateway_token",),
    "models": ("internal_token",),
}
MIN_SECRET = 32
MIN_PASSWORD = 16
VERIFIED = {"verify-ca", "verify-full"}


class UnsafeConfiguration(RuntimeError):
    pass


def is_https(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname)


def secret_problems(settings: Settings, service: Service) -> list[str]:
    problems = []
    names = SECRETS[service]
    if service == "gateway" and settings.webhook.project:
        names = (*names, "webhook_secret")
    if service in ("worker", "models") and settings.connection_key.get_secret_value():
        names = (*names, "connection_key")
    seen: dict[str, str] = {}
    for name in names:
        for variant, value in zip((name, f"{name}_previous"), settings.accepted(name), strict=False):
            if value == Settings.model_fields[name].get_default().get_secret_value():
                problems.append(f"{variant} still uses the built-in development value")
            elif len(value) < MIN_SECRET:
                problems.append(f"{variant} must have at least {MIN_SECRET} characters")
            if value in seen:
                problems.append(f"{variant} repeats {seen[value]}")
            seen[value] = variant
    return problems


def database_problems(settings: Settings, service: Service) -> list[str]:
    name = f"db.{DATABASES[service]}"
    try:
        url = make_url(getattr(settings.db, DATABASES[service]).get_secret_value())
    except ArgumentError:
        return [f"{name} is not a database address"]
    problems = []
    if url.query.get("sslmode") not in VERIFIED:
        problems.append(f"{name} must set sslmode to verify-full or verify-ca")
    password = url.password
    if password is None and "sslcert" not in url.query:
        problems.append(f"{name} has neither a password nor a client certificate")
    if password is not None and (password == url.username or len(str(password)) < MIN_PASSWORD):
        problems.append(f"{name} needs a password of at least {MIN_PASSWORD} characters")
    if url.username != ROLES[service]:
        problems.append(f"{name} must sign in as {ROLES[service]}")
    return problems


def transport_problems(settings: Settings, service: Service) -> list[str]:
    transport = settings.transport
    if transport.mode == "plain":
        return ["transport.mode must be tls or mesh"]
    if transport.mode == "mesh":
        return []
    problems = []
    if service != "worker":
        problems += [
            f"transport.{name} must name a readable file"
            for name in ("certificate", "key")
            if (path := getattr(transport, name)) is None or not Path(path).is_file()
        ]
    if transport.authority is not None and not transport.authority.is_file():
        problems.append("transport.authority must name a readable file")
    peers = {
        "api": [("manager.url", settings.manager.url)] if settings.manager.url else [],
        "worker": [("gateway.url", settings.gateway.url)]
        + ([("model.url", settings.model.url)] if settings.model.enabled else []),
        "gateway": [],
        "models": [("manager.ollama_url", settings.manager.ollama_url)],
    }
    return problems + [f"{name} must use https" for name, url in peers[service] if not is_https(url)]


def api_problems(settings: Settings) -> list[str]:
    checks = (
        (not settings.secure_cookies, "secure_cookies must be true"),
        (not is_https(settings.auth.public_url), "auth.public_url must use https"),
        (settings.auth.demo_mode, "auth.demo_mode must be false"),
        (bool(secret_from_environment("TRACER_DEMO_REVIEWER")), "TRACER_DEMO_REVIEWER must not be set"),
        (
            settings.oidc.enabled and settings.auth.local_login == "all",
            "auth.local_login must be admin or off when single sign-on is configured",
        ),
        (
            settings.oidc.enabled and not is_https(settings.oidc.issuer),
            "oidc.issuer must use https",
        ),
        (
            0 < len(settings.scim_token.get_secret_value()) < MIN_SECRET,
            f"scim_token must have at least {MIN_SECRET} characters",
        ),
        (bool(settings.setup_token.get_secret_value()), "setup_token must not be set"),
        (
            0 < len(settings.metrics_token.get_secret_value()) < MIN_SECRET,
            f"metrics_token must have at least {MIN_SECRET} characters",
        ),
        (
            "*" in settings.auth.trusted_proxies,
            "auth.trusted_proxies must name the proxies it trusts",
        ),
    )
    return [problem for failed, problem in checks if failed]


def problems(settings: Settings, service: Service) -> list[str]:
    if settings.deployment != "production":
        return []
    found = secret_problems(settings, service)
    found += database_problems(settings, service)
    found += transport_problems(settings, service)
    if service == "api":
        found += api_problems(settings)
        if settings.intake.registry is not None and not settings.intake.registry.is_file():
            found.append("intake.registry must name a readable file")
    for name, authority in (
        ("oidc", settings.oidc.authority if service == "api" else None),
        ("connectors", settings.connectors.authority if service == "gateway" else None),
    ):
        if authority is not None and not authority.is_file():
            found.append(f"{name}.authority must name a readable file")
    if service == "gateway" and settings.connectors.registry is not None:
        if not settings.connectors.registry.is_file():
            found.append("connectors.registry must name a readable file")
        if bool(settings.connectors.proxy) == settings.connectors.direct_egress:
            found.append(
                "connected sources need connectors.proxy, or connectors.direct_egress when the network"
                " itself limits where the gateway can connect"
            )
    if service in ("worker", "models") and settings.model.enabled and not settings.model.digest:
        found.append("model.digest must pin the approved model")
    if service in ("gateway", "api"):
        storage = settings.storage
        if storage.encryption == "none":
            found.append("storage.encryption must name how stored data is encrypted")
        elif storage.encryption == "customer_managed" and not storage.key_reference:
            found.append("storage.key_reference must name the customer-managed key")
    return found


def require_ready(settings: Settings, service: Service) -> None:
    if found := problems(settings, service):
        raise UnsafeConfiguration(f"refusing to start the {service} service: " + "; ".join(found))
