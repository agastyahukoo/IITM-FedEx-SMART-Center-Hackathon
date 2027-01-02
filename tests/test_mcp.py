"""Access tokens and the read-only tools that assistants use."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import make_settings
from tests.test_api_core import login
from tests.test_review import published
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.api.mcp import TOOLS


class Assistant:
    """Speaks the protocol with an access token and no browser session."""

    def __init__(self, client: TestClient, token: str) -> None:
        self.client, self.token, self.count = client, token, 0

    def send(self, method: str, params: dict[str, Any] | None = None, **headers: str) -> Any:
        self.count += 1
        body = {"jsonrpc": "2.0", "id": self.count, "method": method, "params": params or {}}
        held = {"Authorization": f"Bearer {self.token}"} | headers
        return self.client.post("/api/v1/mcp", json=body, headers=held)

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        found = self.send("tools/call", {"name": tool, "arguments": arguments}).json()["result"]
        assert isinstance(found, dict)
        return found


@pytest.fixture
def app_client(tmp_path: Path, api_db: Engine) -> Iterator[TestClient]:
    ensure_reviewer(api_db, "rita", "correct horse", "reviewer")
    with TestClient(create_app(make_settings(tmp_path), api_db)) as client:
        yield client


def new_token(client: TestClient, label: str = "Claude Code") -> tuple[str, dict[str, str]]:
    csrf = login(client)
    made = client.post("/api/v1/tokens", json={"label": label}, headers=csrf)
    assert made.status_code == 201
    return made.json()["token"], csrf


async def test_an_assistant_reads_reports_and_their_evidence(
    tmp_path: Path, app_client: TestClient, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    report: Any = await published(tmp_path, migrator_engine, gateway_db, worker_db)
    incident = report["identity"]["incident_id"]
    token, _ = new_token(app_client)
    app_client.cookies.clear()
    it = Assistant(app_client, token)
    hello = it.send("initialize", {"protocolVersion": "2025-06-18"}).json()["result"]
    assert hello["protocolVersion"] == "2025-06-18" and hello["serverInfo"]["name"] == "tracer"
    assert it.send("initialize", {"protocolVersion": "1999-01-01"}).json()["result"]["protocolVersion"]
    tools = it.send("tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == set(TOOLS)
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert incident in it.call("list_incidents")["content"][0]["text"]
    assert it.call("get_report", incident_id=incident)["content"][0]["text"].startswith("# Incident")
    assert (
        '"evidence_id": "E1"'
        in it.call("get_evidence", incident_id=incident, evidence_ids=["E1"])["content"][0]["text"]
    )
    change = it.call("get_proposed_change", incident_id=incident)
    assert report["recommendation"]["description"][:40] in change["content"][0]["text"]


def test_mistakes_are_explained(app_client: TestClient) -> None:
    token, _ = new_token(app_client)
    it = Assistant(app_client, token)
    assert it.call("get_report", incident_id="INC-none")["isError"] is True
    assert it.call("get_report")["isError"] is True
    assert it.call("get_evidence", incident_id="INC-none", evidence_ids="E1")["isError"] is True
    assert it.send("tools/call", {"name": "delete_everything"}).json()["error"]["code"] == -32602
    assert it.send("resources/list").json()["error"]["code"] == -32601
    held = {"Authorization": f"Bearer {token}"}
    assert app_client.post("/api/v1/mcp", content=b"{", headers=held).json()["error"]["code"] == -32700
    assert app_client.post("/api/v1/mcp", json=[1], headers=held).json()["error"]["code"] == -32600
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert app_client.post("/api/v1/mcp", json=note, headers=held).status_code == 202
    assert app_client.get("/api/v1/mcp").status_code == 405


def test_a_token_opens_nothing_but_the_read_only_tools(app_client: TestClient) -> None:
    token, csrf = new_token(app_client)
    app_client.cookies.clear()
    held = {"Authorization": f"Bearer {token}"}
    assert app_client.get("/api/v1/incidents", headers=held).status_code == 401
    cookie = next(
        iter(
            app_client.post(
                "/api/v1/auth/login", json={"username": "rita", "password": "correct horse"}
            ).cookies
        )
    )
    app_client.cookies.clear()
    app_client.cookies.set(cookie, token)
    assert app_client.get("/api/v1/incidents").status_code == 401
    app_client.cookies.clear()
    assert Assistant(app_client, token).send("ping").status_code == 200
    for wrong in ("", "trc_nope", "plain"):
        assert Assistant(app_client, wrong).send("ping").status_code == 401
    other_site = Assistant(app_client, token).send("ping", Origin="https://evil.example")
    assert other_site.status_code == 403


def test_tokens_are_listed_without_the_secret_and_end(
    app_client: TestClient, migrator_engine: Engine, api_db: Engine
) -> None:
    token, csrf = new_token(app_client, "  My   laptop ")
    listed = app_client.get("/api/v1/tokens").json()["tokens"]
    mine = [t for t in listed if t["label"] == "My laptop"]
    assert len(mine) == 1 and token not in str(listed)
    ensure_reviewer(api_db, "sam", "correct horse", "reviewer")
    theirs = login(app_client, "sam")
    assert app_client.delete(f"/api/v1/tokens/{mine[0]['token_id']}", headers=theirs).status_code == 404
    csrf = login(app_client)
    assert app_client.delete(f"/api/v1/tokens/{mine[0]['token_id']}", headers=csrf).status_code == 200
    assert Assistant(app_client, token).send("ping").status_code == 401
    late, _ = new_token(app_client, "late")
    with migrator_engine.begin() as connection:
        connection.execute(
            text("update sessions set expires_at = now() - interval '1 minute' where label = 'late'")
        )
    assert Assistant(app_client, late).send("ping").status_code == 401
