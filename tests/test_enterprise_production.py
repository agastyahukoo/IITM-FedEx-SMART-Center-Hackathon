import hashlib
import hmac
import json
import logging
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Engine, text

from eval.inprocess import Engines, own_database, role_url
from tests.test_api_core import login
from tracer.api.app import create_app
from tracer.api.deps import DEFAULT_PASSWORD, UnsafeDefaults, ensure_reviewer
from tracer.common.logging import configure_logging, get_logger
from tracer.common.production import SECRETS, UnsafeConfiguration, problems, require_ready
from tracer.common.secret_files import SecretFileError, secret_paths, variable_of
from tracer.common.settings import Settings
from tracer.common.timeutil import iso, utcnow
from tracer.common.transport import client_tls, public_tls, server_options
from tracer.db.access import intake_key
from tracer.db.engine import make_engine
from tracer.db.tenant_access import AccessMap, configure
from tracer.gateway.app import create_app as gateway_app
from tracer.manager.app import create_app as manager_app

KEY = {name: f"{name}-{'k' * 40}" for name in ("session", "webhook", "gateway", "internal")}
SERVICES = ("api", "worker", "gateway", "models")


def database(role: str, password: str = "a-long-database-password", mode: str = "verify-full") -> str:
    return f"postgresql+psycopg://{role}:{password}@db.internal/tracer?sslmode={mode}"


def production(tmp_path: Path, **changes: object) -> Settings:
    pem = tmp_path / "service.pem"
    pem.write_text("placeholder")
    values: dict[str, object] = {
        "deployment": "production",
        "session_secret": KEY["session"],
        "webhook_secret": KEY["webhook"],
        "gateway_token": KEY["gateway"],
        "internal_token": KEY["internal"],
        "secure_cookies": True,
        "auth": {"public_url": "https://tracer.example.org", "local_login": "admin"},
        "transport": {"mode": "tls", "certificate": pem, "key": pem},
        "storage": {"encryption": "customer_managed", "key_reference": "projects/example/keys/tracer"},
        "gateway": {"url": "https://gateway:8081"},
        "manager": {"url": "https://models:8090", "ollama_url": "https://ollama:11434"},
        "model": {"url": "https://ollama:11434", "digest": "sha256:" + "a" * 64},
        "db": {
            "api_url": database("app_api"),
            "worker_url": database("app_worker"),
            "gateway_url": database("app_gateway"),
            "models_url": database("app_models"),
        },
    }
    return Settings(**(values | changes))


@pytest.mark.parametrize("service", SERVICES)
def test_a_complete_production_configuration_has_no_problems(tmp_path: Path, service: str) -> None:
    assert problems(production(tmp_path), service) == []


@pytest.mark.parametrize("service", SERVICES)
def test_no_service_starts_in_production_on_development_defaults(service: str) -> None:
    settings = Settings(deployment="production")
    with pytest.raises(UnsafeConfiguration) as refused:
        require_ready(settings, service)
    message = str(refused.value)
    for name in SECRETS[service]:
        assert f"{name} still uses the built-in development value" in message
    assert "sslmode" in message and "transport.mode" in message
    assert not any(secret in message for secret in settings.held_secrets())


def test_the_demo_configuration_is_not_held_to_production_rules() -> None:
    for service in SERVICES:
        assert problems(Settings(), service) == []


@pytest.mark.parametrize("build", [create_app, gateway_app, manager_app])
def test_each_server_checks_before_it_touches_the_database(build: object) -> None:
    with pytest.raises(UnsafeConfiguration):
        build(Settings(deployment="production"))  # type: ignore[operator]


@pytest.mark.parametrize(
    ("service", "changes", "expected"),
    [
        ("api", {"session_secret": "short"}, "session_secret must have at least 32"),
        ("api", {"internal_token": KEY["session"]}, "internal_token repeats session_secret"),
        ("api", {"webhook_secret_previous": "dev-webhook-secret"}, "webhook_secret_previous still uses"),
        ("api", {"secure_cookies": False}, "secure_cookies"),
        ("api", {"auth": {"public_url": "http://tracer.example.org"}}, "auth.public_url"),
        ("api", {"auth": {"public_url": "https://x.example", "demo_mode": True}}, "auth.demo_mode"),
        ("api", {"auth": {"public_url": "https://x.example", "trusted_proxies": "*"}}, "trusted_proxies"),
        ("api", {"oidc": {"issuer": "http://idp", "client_id": "t"}}, "oidc.issuer"),
        ("api", {"scim_token": "short"}, "scim_token"),
        ("api", {"db": {"api_url": database("app_api", mode="require")}}, "sslmode"),
        ("api", {"db": {"api_url": database("migrator")}}, "sign in as app_api"),
        ("api", {"db": {"api_url": "postgresql+psycopg://app_api@db/tracer?sslmode=verify-full"}}, "neither"),
        ("gateway", {"db": {"gateway_url": database("app_gateway", "app_gateway")}}, "password of at least"),
        ("gateway", {"storage": {}}, "storage.encryption"),
        ("gateway", {"storage": {"encryption": "customer_managed"}}, "storage.key_reference"),
        ("gateway", {"transport": {}}, "transport.mode"),
        ("gateway", {"transport": {"mode": "tls"}}, "transport.certificate"),
        ("worker", {"gateway": {"url": "http://gateway:8081"}}, "gateway.url must use https"),
        ("worker", {"model": {"url": "https://ollama:11434"}}, "model.digest"),
        ("worker", {"connection_key": "short"}, "connection_key must have at least 32"),
        ("models", {"connection_key": KEY["internal"]}, "connection_key repeats internal_token"),
    ],
)
def test_each_unsafe_choice_is_named(
    tmp_path: Path, service: str, changes: dict[str, object], expected: str
) -> None:
    found = problems(production(tmp_path, **changes), service)
    assert any(expected in problem for problem in found), found


def test_a_service_mesh_may_carry_the_transport(tmp_path: Path) -> None:
    settings = production(tmp_path, transport={"mode": "mesh"}, gateway={"url": "http://gateway:8081"})
    assert problems(settings, "worker") == []


def mapping(key: str) -> AccessMap:
    digest = hashlib.sha256(key.encode()).hexdigest()
    project = {"key": "orders", "name": "orders", "members": {"north": "owner"}, "intake_digest": digest}
    return AccessMap.model_validate(
        {"organizations": [{"key": "north", "name": "north", "projects": [project]}]}
    )


@contextmanager
def api_database(name: str) -> Iterator[tuple[Engines, Engine]]:
    with own_database(name) as engines:
        api = make_engine(role_url("app_api", str(engines.migrator.url.database)))
        try:
            yield engines, api
        finally:
            api.dispose()


def test_production_needs_project_access_and_changed_passwords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = production(tmp_path)
    with api_database("tracer_production_test") as (engines, api):
        with pytest.raises(UnsafeDefaults, match="project access is not enforced"):
            create_app(settings, api)
        ensure_reviewer(api, "north", "a northern passphrase")
        configure(engines.migrator, mapping(KEY["webhook"]), apply=True)
        with api.connect() as connection:
            assert connection.scalar(text("select tracer_enforced()"))
        client = TestClient(create_app(settings, api), base_url="https://testserver")
        answer = client.get("/api/v1/healthz")
        assert answer.status_code == 200
        assert "max-age" in answer.headers["strict-transport-security"]
        assert answer.headers["cache-control"] == "no-store"
        monkeypatch.setenv("TRACER_ADMIN", f"admin:{DEFAULT_PASSWORD}")
        with pytest.raises(UnsafeDefaults, match="default password"):
            create_app(settings, api)


def test_every_secret_can_come_from_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = secret_paths(Settings)
    assert ("db", "api_url") in paths and ("oidc", "client_secret") in paths and ("scim_token",) in paths
    for index, path in enumerate(paths):
        held = tmp_path / str(index)
        held.write_text(f"value-{index}\n")
        monkeypatch.delenv(variable_of(path), raising=False)
        monkeypatch.setenv(variable_of(path) + "_FILE", str(held))
    settings = Settings()
    for index, path in enumerate(paths):
        value: object = settings
        for name in path:
            value = getattr(value, name)
        assert value.get_secret_value() == f"value-{index}"  # type: ignore[attr-defined]


def test_a_secret_file_problem_is_named_without_its_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TRACER_SESSION_SECRET", raising=False)
    held = tmp_path / "held"
    cases = {"missing": None, "empty": b" \n", "binary": b"\xff\xfeprivate-part", "large": b"x" * 70000}
    for name, content in cases.items():
        target = held.with_suffix(f".{name}")
        if content is not None:
            target.write_bytes(content)
        monkeypatch.setenv("TRACER_SESSION_SECRET_FILE", str(target))
        with pytest.raises(SecretFileError) as problem:
            Settings()
        assert "TRACER_SESSION_SECRET_FILE" in str(problem.value) and "private" not in str(problem.value)
    held.write_text("from-file")
    monkeypatch.setenv("TRACER_SESSION_SECRET_FILE", str(held))
    monkeypatch.setenv("TRACER_SESSION_SECRET", "from-environment")
    with pytest.raises(SecretFileError, match="not both"):
        Settings()


def test_a_rejected_setting_never_repeats_its_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRACER_AUTH__SESSION_HOURS", "private-value-in-the-wrong-place")
    with pytest.raises(ValidationError) as problem:
        Settings()
    assert "private-value" not in str(problem.value)


def test_logs_hide_configured_secrets(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    settings = production(tmp_path)
    configure_logging(settings)
    try:
        get_logger("test").warning(
            f"refused {KEY['gateway']}",
            address=settings.db.api_url.get_secret_value(),
            nested={"items": [KEY["internal"], "a-long-database-password"]},
        )
    finally:
        configure_logging()
        logging.getLogger().handlers.clear()
    shown = capsys.readouterr().out
    assert "[hidden]" in shown and "refused" in shown
    assert not any(secret in shown for secret in settings.held_secrets())


def rotated(tmp_path: Path, name: str, new: str) -> Settings:
    base = production(tmp_path)
    return production(tmp_path, **{name: new, f"{name}_previous": getattr(base, name).get_secret_value()})


def test_a_rotated_session_secret_keeps_open_sessions_working(
    tmp_path: Path, migrator_engine: Engine, api_db: Engine
) -> None:
    ensure_reviewer(api_db, "rotating", "a rotating passphrase")
    plain = Settings(session_secret="first-" + "s" * 40, ui_dir=tmp_path)
    client = TestClient(create_app(plain, api_db))
    held = login(client, "rotating", "a rotating passphrase")
    cookies = dict(client.cookies)
    changed = Settings(
        session_secret="second-" + "s" * 40, session_secret_previous="first-" + "s" * 40, ui_dir=tmp_path
    )
    after = TestClient(create_app(changed, api_db), cookies=cookies)
    fresh = after.get("/api/v1/auth/me").json()["csrf_token"]
    assert fresh != next(iter(held.values()))
    dropped = Settings(session_secret="second-" + "s" * 40, ui_dir=tmp_path)
    late = TestClient(create_app(dropped, api_db), cookies=cookies)
    assert late.post("/api/v1/auth/logout", headers=held).status_code == 403
    assert after.post("/api/v1/auth/logout", headers=held).status_code == 200


def alert(client: TestClient, key: str, body: dict[str, object]) -> int:
    raw, sent = json.dumps(body).encode(), iso(utcnow())
    signature = hmac.new(key.encode(), f"{sent}.".encode() + raw, hashlib.sha256).hexdigest()
    headers = {"x-tracer-timestamp": sent, "x-tracer-signature": signature}
    return client.post("/api/v1/alerts", content=raw, headers=headers).status_code


def test_a_rotated_webhook_secret_works_before_and_after_the_access_map_changes(tmp_path: Path) -> None:
    old, new = "old-" + "w" * 40, "new-" + "w" * 40

    settings = Settings(
        webhook={"project": "orders"}, webhook_secret=new, webhook_secret_previous=old, ui_dir=tmp_path
    )
    with api_database("tracer_rotation_test") as (engines, api):
        ensure_reviewer(api, "north", "a northern passphrase")
        configure(engines.migrator, mapping(old), apply=True)
        assert intake_key(api, settings, "orders") == old
        client = TestClient(create_app(settings, api))
        assert [alert(client, key, {"project": "orders"}) for key in (old, new, "guess")] == [422, 422, 401]
        rekey(engines, new)
        assert intake_key(api, settings, "orders") == new
        assert [alert(client, key, {"project": "orders"}) for key in (old, new, "guess")] == [422, 422, 401]
        dropped = TestClient(
            create_app(
                settings.model_copy(update={"webhook_secret_previous": type(settings.webhook_secret)("")}),
                api,
            )
        )
        assert [alert(dropped, key, {"project": "orders"}) for key in (old, new)] == [401, 422]


def rekey(engines: Engines, key: str) -> None:
    with engines.migrator.begin() as connection:
        connection.execute(
            text("update projects set intake_digest = :d where project_scope = 'orders'"),
            {"d": hashlib.sha256(key.encode()).hexdigest()},
        )


def test_internal_services_accept_both_tokens_only_while_rotating(tmp_path: Path) -> None:
    during = Settings(
        gateway_token="new-token",
        gateway_token_previous="old-token",
        internal_token="new-token",
        internal_token_previous="old-token",
    )
    after = Settings(gateway_token="new-token", internal_token="new-token")

    class Quiet:
        async def read(self, body: object) -> None:
            raise AssertionError("not reached")

    for settings, expected in ((during, {"old-token": 400, "new-token": 400}), (after, {"old-token": 401})):
        client = TestClient(gateway_app(settings, Quiet()))  # type: ignore[arg-type]
        for token, status in expected.items():
            answer = client.post("/v1/read", json=[], headers={"authorization": f"Bearer {token}"})
            assert answer.status_code == status
        assert client.post("/v1/read", json=[], headers={"authorization": "Bearer "}).status_code == 401
        manager = TestClient(manager_app(settings))
        for token, status in expected.items():
            answer = manager.get("/verifications/none", headers={"x-tracer-internal": token})
            assert answer.status_code == (404 if status == 400 else 401)


def test_internal_transport_is_encrypted_and_verified(tmp_path: Path) -> None:
    certificate, key = tmp_path / "server.pem", tmp_path / "server.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
        + ["-keyout", str(key), "-out", str(certificate), "-days", "2", "-subj", "/CN=localhost"]
        + ["-addext", "subjectAltName=DNS:localhost"],
        check=True,
        capture_output=True,
    )
    transport = {"mode": "tls", "certificate": certificate, "key": key, "authority": certificate}
    settings = Settings(transport=transport)
    app = FastAPI()
    app.get("/")(lambda: {"ok": True})
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", **server_options(settings))
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        with httpx.Client(verify=client_tls(settings), trust_env=False) as client:
            assert client.get(f"https://localhost:{port}/").json() == {"ok": True}
        with httpx.Client(verify=public_tls(certificate), trust_env=False) as client:
            assert client.get(f"https://localhost:{port}/").json() == {"ok": True}
        with (
            httpx.Client(verify=ssl.create_default_context(), trust_env=False) as client,
            pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"),
        ):
            client.get(f"https://localhost:{port}/")
    finally:
        server.should_exit = True
        thread.join(5)


def test_a_private_authority_adds_to_the_public_ones(tmp_path: Path) -> None:
    usual = ssl.create_default_context().cert_store_stats()["x509_ca"]
    authority = tmp_path / "authority.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
        + ["-keyout", str(tmp_path / "authority.key"), "-out", str(authority), "-days", "2"]
        + ["-subj", "/CN=Example authority", "-addext", "basicConstraints=critical,CA:TRUE"],
        check=True,
        capture_output=True,
    )
    trusted = public_tls(authority)
    assert isinstance(trusted, ssl.SSLContext) and trusted.check_hostname
    assert trusted.cert_store_stats()["x509_ca"] == usual + 1
    assert public_tls(None) is True


def test_forwarded_addresses_are_trusted_only_from_named_proxies() -> None:
    assert server_options(Settings(), public=True)["proxy_headers"] is False
    named = Settings(auth={"trusted_proxies": "10.0.0.5"})
    assert server_options(named, public=True)["forwarded_allow_ips"] == "10.0.0.5"
    assert server_options(named)["proxy_headers"] is False
