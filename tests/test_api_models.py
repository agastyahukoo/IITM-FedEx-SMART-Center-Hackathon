import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import make_settings
from tests.test_model_profiles import activate
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer

SSE = 'data: {"state": "downloading", "percent": 40.0}\n\ndata: {"state": "complete", "percent": 100.0}\n\n'


class FakeModelService:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/events"):
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(SSE.encode())
            )
        if request.url.path == "/hardware":
            return httpx.Response(200, json={"cpu_model": "x", "gpus": []})
        return httpx.Response(
            200, json={"ok": True, "path": request.url.path, "query": str(request.url.query)}
        )


class Rig:
    def __init__(self, tmp_path: Path, engine: Engine, **settings: Any) -> None:
        self.models = FakeModelService()
        self.engine = engine
        app = create_app(
            make_settings(tmp_path, **settings), engine, httpx.MockTransport(self.models.handler)
        )
        ensure_reviewer(engine, "ada", "admin password", "admin")
        ensure_reviewer(engine, "rita", "correct horse", "reviewer")
        self.client = TestClient(app)

    def login(self, user: str, password: str) -> dict[str, str]:
        response = self.client.post("/api/v1/auth/login", json={"username": user, "password": password})
        assert response.status_code == 200
        return {"X-CSRF-Token": response.json()["csrf_token"]}

    def as_admin(self) -> dict[str, str]:
        return self.login("ada", "admin password")

    def as_reviewer(self) -> dict[str, str]:
        return self.login("rita", "correct horse")


@pytest.fixture
def rig(tmp_path: Path, api_db: Engine, migrator_engine: Engine) -> Iterator[Rig]:
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from setup_state"))
    yield Rig(tmp_path, api_db)


MUTATIONS = [
    ("POST", "/api/v1/models/downloads", {"name": "qwen3:8b"}),
    ("POST", "/api/v1/models/downloads/abcdefabcdef/cancel", None),
    ("POST", "/api/v1/models/verifications", {"name": "qwen3:8b"}),
    ("POST", "/api/v1/models/active", {"name": "qwen3:8b"}),
    ("DELETE", "/api/v1/models/installed?name=qwen3:8b", None),
    ("POST", "/api/v1/models/installed/eject", {"name": "qwen3:8b"}),
    ("PUT", "/api/v1/setup/state", {"step": 2}),
    ("POST", "/api/v1/setup/reviewer", {"username": "newbie", "password": "long enough pw"}),
    ("POST", "/api/v1/setup/complete", None),
]
READS = ["hardware", "catalogue", "installed", "status", "downloads", "browse?source=ollama&q=llama"]


def send(rig: Rig, method: str, path: str, body: Any, headers: dict[str, str]) -> httpx.Response:
    return rig.client.request(method, path, json=body, headers=headers)


def test_unauthenticated_requests_are_refused(rig: Rig) -> None:
    for method, path, body in MUTATIONS:
        assert send(rig, method, path, body, {}).status_code == 401
    for read in READS:
        assert rig.client.get(f"/api/v1/models/{read}").status_code == 401
    assert rig.client.get("/api/v1/setup/state").status_code == 401


def test_reviewers_cannot_open_the_manager_or_change_anything(rig: Rig) -> None:
    headers = rig.as_reviewer()
    for method, path, body in MUTATIONS:
        assert send(rig, method, path, body, headers).status_code == 403, path
    for read in READS:
        assert rig.client.get(f"/api/v1/models/{read}").status_code == 403, read
    assert rig.client.get("/api/v1/setup/state").status_code == 403
    assert rig.models.requests == []


def test_every_change_needs_a_csrf_token_even_for_admins(rig: Rig) -> None:
    rig.as_admin()
    for method, path, body in MUTATIONS:
        assert send(rig, method, path, body, {}).status_code == 403, path
        assert send(rig, method, path, body, {"X-CSRF-Token": "forged"}).status_code == 403, path
    assert rig.models.requests == []


def test_admin_requests_reach_the_model_service_with_the_internal_token(rig: Rig) -> None:
    headers = rig.as_admin()
    assert rig.client.get("/api/v1/models/hardware").json()["cpu_model"] == "x"
    response = send(rig, "POST", "/api/v1/models/verifications", {"name": "qwen3:8b"}, headers)
    assert response.status_code == 200
    forwarded = rig.models.requests[-1]
    assert forwarded.headers["x-tracer-internal"] == "dev-internal-token"
    assert forwarded.headers["x-tracer-user"] == "ada"
    assert json.loads(forwarded.content) == {"name": "qwen3:8b"}


def test_download_progress_is_relayed_as_server_sent_events(rig: Rig) -> None:
    rig.as_admin()
    response = rig.client.get("/api/v1/models/downloads/abcdefabcdef/events")
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"state": "complete"' in response.text
    assert rig.client.get("/api/v1/models/downloads/NOTHEX/events").status_code == 404


def test_the_api_only_forwards_known_routes(rig: Rig) -> None:
    rig.as_admin()
    for path in ("secrets", "%2e%2e/hardware", "verifications/%2e%2e/active", "downloads/x/y/z/events"):
        assert rig.client.get(f"/api/v1/models/{path}").status_code in {404, 422}


def test_an_unreachable_model_service_is_reported_not_leaked(tmp_path: Path, api_db: Engine) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    app = create_app(make_settings(tmp_path), api_db, httpx.MockTransport(broken))
    ensure_reviewer(api_db, "ada", "admin password", "admin")
    client = TestClient(app)
    client.post("/api/v1/auth/login", json={"username": "ada", "password": "admin password"})
    response = client.get("/api/v1/models/hardware")
    assert response.status_code == 503 and "not reachable" in response.json()["detail"]


def test_evaluation_lock_rejects_every_change_on_the_server(tmp_path: Path, api_db: Engine) -> None:
    rig = Rig(tmp_path, api_db, eval_lock=True, model={"digest": "sha256:pinned", "name": "qwen3:8b"})
    headers = rig.as_admin()
    for method, path, body in MUTATIONS:
        assert send(rig, method, path, body, headers).status_code == 423, path
    assert rig.models.requests == []
    assert rig.client.get("/api/v1/models/catalogue").status_code == 200
    status = rig.client.get("/api/v1/setup/status").json()
    assert status["eval_locked"] is True and status["needs_setup"] is False


def test_locked_mode_shows_the_pinned_model_to_every_user(tmp_path: Path, api_db: Engine) -> None:
    rig = Rig(tmp_path, api_db, eval_lock=True, model={"digest": "sha256:pinned", "name": "qwen3:8b"})
    rig.as_reviewer()
    shown = rig.client.get("/api/v1/models/active").json()
    assert shown["locked"] is True and shown["active"]["name"] == "qwen3:8b"
    assert shown["active"]["digest"] == "sha256:pinned"


def test_lock_needs_both_the_flag_and_a_preset_digest(tmp_path: Path, api_db: Engine) -> None:
    assert make_settings(tmp_path, eval_lock=True).locked is False
    assert make_settings(tmp_path, model={"digest": "sha256:x"}).locked is False


def test_offline_blocks_downloads_and_browsing_with_a_reason(tmp_path: Path, api_db: Engine) -> None:
    rig = Rig(tmp_path, api_db, offline=True)
    headers = rig.as_admin()
    refused = send(rig, "POST", "/api/v1/models/downloads", {"name": "qwen3:8b"}, headers)
    assert refused.status_code == 409 and "offline" in refused.json()["detail"]
    assert rig.client.get("/api/v1/models/browse?source=ollama&q=llama").status_code == 409
    assert rig.client.get("/api/v1/models/installed").status_code == 200
    assert send(rig, "POST", "/api/v1/models/verifications", {"name": "qwen3:8b"}, headers).status_code == 200
    assert rig.client.get("/api/v1/setup/status").json()["offline"] is True


def test_setup_progress_is_remembered_and_resumes(rig: Rig) -> None:
    headers = rig.as_admin()
    assert rig.client.get("/api/v1/setup/status").json()["needs_setup"] is True
    assert rig.client.get("/api/v1/setup/state").json()["step"] == 1
    saved = send(rig, "PUT", "/api/v1/setup/state", {"step": 4, "model_name": "qwen3:8b"}, headers)
    assert saved.status_code == 200
    again = rig.client.get("/api/v1/setup/state").json()
    assert (again["step"], again["model_name"], again["completed"]) == (4, "qwen3:8b", False)
    assert send(rig, "PUT", "/api/v1/setup/state", {"step": 9}, headers).status_code == 422


def test_setup_cannot_complete_without_an_active_verified_model(
    rig: Rig, migrator_engine: Engine, models_db: Engine
) -> None:
    headers = rig.as_admin()
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from active_model"))
    assert send(rig, "POST", "/api/v1/setup/complete", None, headers).status_code == 409
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    assert send(rig, "POST", "/api/v1/setup/complete", None, headers).status_code == 200
    assert rig.client.get("/api/v1/setup/status").json()["needs_setup"] is False


def test_setup_can_finish_with_rules_only_when_the_administrator_says_so(
    rig: Rig, migrator_engine: Engine, models_db: Engine
) -> None:
    headers = rig.as_admin()
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from active_model"))
        connection.execute(text("delete from setup_state"))
    route = "/api/v1/setup/complete"
    assert send(rig, "POST", route, {"rules_only": False}, headers).status_code == 409
    assert rig.client.get("/api/v1/models/active").json()["rules_only"] is False
    assert send(rig, "POST", route, {"rules_only": True}, headers).status_code == 200
    assert rig.client.get("/api/v1/setup/status").json()["needs_setup"] is False
    assert rig.client.get("/api/v1/models/active").json()["rules_only"] is True
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    assert rig.client.get("/api/v1/models/active").json()["rules_only"] is False


def test_first_reviewer_account_is_created_with_the_reviewer_role(rig: Rig, migrator_engine: Engine) -> None:
    headers = rig.as_admin()
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from reviewers where username like 'newbie%'"))
    body = {"username": "newbie", "password": "long enough pw"}
    assert send(rig, "POST", "/api/v1/setup/reviewer", body, headers).status_code == 201
    assert send(rig, "POST", "/api/v1/setup/reviewer", body, headers).status_code == 409
    assert (
        send(rig, "POST", "/api/v1/setup/reviewer", {**body, "username": "Bad Name"}, headers).status_code
        == 422
    )
    assert (
        send(rig, "POST", "/api/v1/setup/reviewer", {**body, "password": "short"}, headers).status_code == 422
    )
    other = TestClient(rig.client.app)
    login = other.post("/api/v1/auth/login", json=body)
    assert login.status_code == 200 and login.json()["role"] == "reviewer"


def test_reviewer_sees_the_active_model_read_only(rig: Rig, models_db: Engine) -> None:
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    rig.as_reviewer()
    shown = rig.client.get("/api/v1/models/active").json()
    assert shown["active"]["name"] == "alpha:4b" and shown["locked"] is False


def test_admin_cannot_record_review_decisions(rig: Rig) -> None:
    headers = rig.as_admin()
    response = rig.client.post(
        "/api/v1/incidents/INC-1/packages/1/review",
        json={
            "fingerprint": "f",
            "expected_revision": 1,
            "idempotency_key": "key-0000001",
            "decision": "approve",
        },
        headers=headers,
    )
    assert response.status_code == 403


def test_disabled_model_never_appears_active(tmp_path: Path, api_db: Engine) -> None:
    rig = Rig(tmp_path, api_db, eval_lock=True, model={"digest": "disabled", "enabled": False})
    rig.as_reviewer()
    shown = rig.client.get("/api/v1/models/active").json()
    assert shown["locked"] and shown["active"] is None
