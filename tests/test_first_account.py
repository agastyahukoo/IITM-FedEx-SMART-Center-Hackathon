from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import make_settings
from tracer.api.app import create_app
from tracer.api.deps import create_first_admin, ensure_reviewer

ROUTE = "/api/v1/setup/account"
TOKEN = "a-token-only-the-window-holds"
BODY = {"token": TOKEN, "username": "owner", "password": "correct horse 9"}


@pytest.fixture
def no_accounts(api_db: Engine, migrator_engine: Engine) -> Iterator[Engine]:
    with migrator_engine.begin() as connection:
        connection.execute(text("truncate reviewers cascade"))
    yield api_db


def client(tmp_path: Path, engine: Engine, address: str = "127.0.0.1", **settings: Any) -> TestClient:
    app = create_app(
        make_settings(tmp_path, **settings),
        engine,
        httpx.MockTransport(lambda _: httpx.Response(200, json={})),
    )
    return TestClient(app, client=(address, 50000))


def test_the_first_account_is_an_administrator_and_can_be_made_once(
    tmp_path: Path, no_accounts: Engine
) -> None:
    app = client(tmp_path, no_accounts, setup_token=TOKEN)
    assert app.get("/api/v1/setup/status").json()["needs_account"] is True
    made = app.post(ROUTE, json=BODY)
    assert made.status_code == 201, made.text
    assert (made.json()["username"], made.json()["role"]) == ("owner", "admin")
    assert app.get("/api/v1/auth/me").json()["username"] == "owner"
    assert app.get("/api/v1/setup/status").json()["needs_account"] is False
    again = app.post(ROUTE, json=BODY | {"username": "second"})
    assert again.status_code == 409
    assert create_first_admin(no_accounts, "third", "correct horse 9") is False


@pytest.mark.parametrize("token", ["", "wrong", TOKEN + "x", "é"])
def test_a_wrong_token_makes_no_account(tmp_path: Path, no_accounts: Engine, token: str) -> None:
    app = client(tmp_path, no_accounts, setup_token=TOKEN)
    assert app.post(ROUTE, json=BODY | {"token": token}).status_code in {404, 422}
    assert app.get("/api/v1/setup/status").json()["needs_account"] is True


def test_no_account_is_offered_without_a_token(tmp_path: Path, no_accounts: Engine) -> None:
    app = client(tmp_path, no_accounts)
    assert app.get("/api/v1/setup/status").json()["needs_account"] is False
    for token in ("", TOKEN):
        assert app.post(ROUTE, json=BODY | {"token": token}).status_code in {404, 422}


def test_only_this_computer_can_make_the_first_account(
    tmp_path: Path, no_accounts: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        client(tmp_path, no_accounts, "10.0.0.7", setup_token=TOKEN).post(ROUTE, json=BODY).status_code == 404
    )
    unsafe = {name: f"{name}-of-this-test" for name in ("gateway_token", "internal_token", "session_secret")}
    unsafe |= {"webhook_secret": "webhook-of-this-test"}
    monkeypatch.setenv("TRACER_BOOTSTRAP_USERS", "")
    opened = client(tmp_path, no_accounts, setup_token=TOKEN, auth={"bind": "0.0.0.0"}, **unsafe)
    assert opened.post(ROUTE, json=BODY).status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"username": "Not Valid"}, {"username": "ab"}, {"password": "short"}, {"password": "owner owner 1"}],
)
def test_the_first_account_follows_the_same_rules(
    tmp_path: Path, no_accounts: Engine, change: dict[str, str]
) -> None:
    app = client(tmp_path, no_accounts, setup_token=TOKEN)
    assert app.post(ROUTE, json=BODY | change).status_code == 422
    assert app.get("/api/v1/setup/status").json()["needs_account"] is True


def test_an_existing_account_closes_the_offer(tmp_path: Path, no_accounts: Engine) -> None:
    ensure_reviewer(no_accounts, "rita", "correct horse", "reviewer")
    app = client(tmp_path, no_accounts, setup_token=TOKEN)
    assert app.get("/api/v1/setup/status").json()["needs_account"] is False
    assert app.post(ROUTE, json=BODY).status_code == 409
