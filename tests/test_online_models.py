import json
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from sqlalchemy import Engine, text

from tests.fakes import FakeOllama
from tests.helpers import make_settings
from tests.test_manager_service import AMPLE, TOKEN
from tests.test_model_profiles import base_deps, queue_run
from tracer.common.connections import ConnectionStore, NotAllowed
from tracer.common.sealing import SealError, seal, unseal
from tracer.manager.app import create_app
from tracer.manager.browse import Browser
from tracer.manager.local import LocalOllama
from tracer.model.client import DisabledModelClient, OllamaClient, remote_host, strict_schema
from tracer.model.schemas import AdviserOutput, DiagnosticianOutput, NarratorOutput, PlannerOutput
from tracer.worker.profiles import ModelRouter

KEY = "sk-test-0123456789abcdef"
CLAUDE = "claude-opus-5-6"
ANSWER = json.dumps(
    {
        "claims": [],
        "open_questions": [],
        "proposed_grade": "Low",
        "doubt": None,
        "doubt_evidence_ids": [],
    }
)


class Providers:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
        self.status = 200
        self.stop = "end_turn"

    def answer(self, host: str, path: str) -> Any:
        if path == "/v1/models" and "anthropic" in host:
            model = {"type": "model", "id": CLAUDE, "display_name": "Claude Opus 5.6"}
            return {"data": [model | {"created_at": "2026-12-01T00:00:00Z"}], "has_more": False}
        if path == "/v1/models":
            names = ("gpt-old", "gpt-new-codex", "gpt-audio", "text-embedding-3")
            return {"data": [{"id": name, "created": n} for n, name in enumerate(names)]}
        if path == "/v1/messages":
            return {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": CLAUDE,
                "content": [{"type": "text", "text": ANSWER}],
                "stop_reason": self.stop,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 300,
                    "output_tokens": 90,
                    "output_tokens_details": {"thinking_tokens": 40},
                },
            }
        if path == "/v1/responses":
            said = [{"type": "output_text", "text": ANSWER}]
            usage = {
                "input_tokens": 200,
                "output_tokens": 80,
                "output_tokens_details": {"reasoning_tokens": 30},
            }
            return {"output": [{"type": "message", "content": said}], "usage": usage}
        if path == "/api/tags":
            return {"models": [{"name": "gpt-oss:120b"}]}
        return {"message": {"content": f"```json\n{ANSWER}\n```"}, "prompt_eval_count": 10, "eval_count": 5}

    def one(self, request: httpx.Request) -> httpx.Response:
        self.note(request)
        return httpx.Response(self.status, json=self.answer(request.url.host, request.url.path))

    def two(self, request: httpx2.Request) -> httpx2.Response:
        self.note(request)
        return httpx2.Response(self.status, json=self.answer(request.url.host, request.url.path))

    def note(self, request: Any) -> None:
        body = json.loads(request.content) if request.content else {}
        self.asked.append((request.url.host, request.url.path, body, dict(request.headers)))

    def transports(self) -> dict[str, Any]:
        plain = httpx.MockTransport(self.one)
        return {"anthropic": httpx2.MockTransport(self.two), "openai": plain, "ollama_cloud": plain}


class Rig:
    def __init__(self, tmp_path: Path, engine: Engine, **settings: Any) -> None:
        self.providers = Providers()
        self.ollama = FakeOllama()
        held = {"online": {"available": True}, "connection_key": "a key for tests"} | settings
        self.settings = make_settings(tmp_path, **held)
        self.settings.manager.model_dir = tmp_path
        app = create_app(
            self.settings,
            engine,
            self.ollama.admin(),
            Browser("", httpx.MockTransport(lambda _: httpx.Response(200, text=""))),
            disk=lambda path: AMPLE,
            transports=self.providers.transports(),
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://models")

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        return await self.client.request(method, path, headers=TOKEN, json=body)

    async def connect(self, provider: str) -> None:
        assert (await self.call("PUT", f"/connections/{provider}", {"allowed": True})).status_code == 200
        assert (await self.call("PUT", f"/connections/{provider}/key", {"key": KEY})).status_code == 200

    async def tested(self, provider: str, name: str) -> dict[str, Any]:
        body = {"name": name, "provider": provider}
        job = (await self.call("POST", "/verifications", body)).json()["verification_id"]
        while (found := (await self.call("GET", f"/verifications/{job}")).json())["state"] == "running":
            pass
        return dict(found)


@pytest.fixture(autouse=True)
def clean(migrator_engine: Engine) -> None:
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from connections"))
        connection.execute(text("delete from connection_events"))


@pytest.fixture
def rig(tmp_path: Path, models_db: Engine) -> Rig:
    return Rig(tmp_path, models_db)


async def test_online_models_are_off_until_an_administrator_allows_them(rig: Rig) -> None:
    listed = {c["connection_id"]: c for c in (await rig.call("GET", "/connections")).json()["connections"]}
    assert {k for k, c in listed.items() if c["allowed"]} == {"model_downloads", "model_search"}
    for provider in ("anthropic", "openai", "ollama_cloud"):
        answer = await rig.call("GET", f"/online/{provider}/models")
        assert answer.status_code == 409 and "Turn it on in Settings" in answer.json()["detail"]
        assert (await rig.tested(provider, "any"))["state"] == "error"
        refused = await rig.call("POST", "/active", {"name": "any", "provider": provider})
        assert refused.status_code == 409
    assert rig.providers.asked == []


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        ({"offline": True}, "offline mode"),
        ({"online": {"available": False}}, "not part of this installation"),
        ({"connection_key": ""}, "no connection key"),
    ],
)
async def test_an_installation_can_rule_online_models_out(
    tmp_path: Path, models_db: Engine, settings: dict[str, Any], said: str
) -> None:
    rig = Rig(tmp_path, models_db, **settings)
    await rig.call("PUT", "/connections/anthropic", {"allowed": True})
    refused = await rig.call("PUT", "/connections/anthropic/key", {"key": KEY})
    assert refused.status_code == 409 and said in refused.json()["detail"]
    assert (await rig.call("GET", "/online/anthropic/models")).status_code == 409
    assert rig.providers.asked == []


async def test_a_key_is_sealed_and_never_returned(rig: Rig, migrator_engine: Engine) -> None:
    await rig.connect("anthropic")
    shown = await rig.call("GET", "/connections")
    assert KEY not in shown.text
    [item] = [c for c in shown.json()["connections"] if c["connection_id"] == "anthropic"]
    assert item["key_hint"] == KEY[-4:] and item["allowed"] is True and item["updated_by"] == "ada"
    assert [e["action"] for e in shown.json()["events"]] == ["key saved", "allowed"]
    with migrator_engine.connect() as connection:
        sealed = connection.scalar(text("select sealed_key from connections"))
    assert KEY not in sealed and unseal(sealed, ["a key for tests"]) == KEY
    with pytest.raises(SealError):
        unseal(sealed, ["another key"])
    assert unseal(seal(KEY, ["old"]), ["new", "old"]) == KEY
    bad = await rig.call("PUT", "/connections/anthropic/key", {"key": "short secret"})
    assert bad.status_code == 422 and "short secret" not in bad.text
    await rig.call("DELETE", "/connections/anthropic/key")
    assert (await rig.call("GET", "/online/anthropic/models")).status_code == 409


@pytest.mark.parametrize(
    ("provider", "name", "host"),
    [
        ("anthropic", CLAUDE, "api.anthropic.com"),
        ("openai", "gpt-new-codex", "api.openai.com"),
        ("ollama_cloud", "gpt-oss:120b", "ollama.com"),
    ],
)
async def test_a_provider_is_listed_tested_activated_and_used(
    rig: Rig, worker_db: Engine, migrator_engine: Engine, provider: str, name: str, host: str
) -> None:
    await rig.connect(provider)
    listed = (await rig.call("GET", f"/online/{provider}/models")).json()["models"]
    assert listed[0]["name"] == name and not any("audio" in m["name"] for m in listed)
    early = await rig.call("POST", "/active", {"name": name, "provider": provider})
    assert early.status_code == 409 and "verification" in early.json()["detail"]
    result = await rig.tested(provider, name)
    assert result["state"] == "done" and result["result"]["passed"], result
    active = (await rig.call("POST", "/active", {"name": name, "provider": provider})).json()["active"]
    assert (active["name"], active["provider"], active["digest"]) == (name, provider, f"online:{provider}")

    router = ModelRouter(rig.settings, worker_db, transports=rig.providers.transports())
    client = (await router.deps_for(base_deps(), queue_run(migrator_engine))).model
    reply = await client.complete("system", "user", DiagnosticianOutput.model_json_schema(), 900, 30)
    assert DiagnosticianOutput.model_validate_json(reply.text).proposed_grade == "Low"
    assert (await client.info()).external == host
    assert {asked[0] for asked in rig.providers.asked} == {host}
    assert all(KEY in str(asked[3]) for asked in rig.providers.asked)
    assert all(KEY not in json.dumps(asked[2]) for asked in rig.providers.asked)

    await rig.call("PUT", f"/connections/{provider}", {"allowed": False})
    stopped = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(stopped.model, DisabledModelClient)


async def test_claude_is_asked_in_the_way_its_api_expects(rig: Rig) -> None:
    await rig.connect("anthropic")
    await rig.tested("anthropic", CLAUDE)
    _, path, body, headers = rig.providers.asked[-1]
    assert path == "/v1/messages" and headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert body["fallbacks"] == "default" and body["output_config"]["effort"] == "low"
    assert not {"temperature", "top_p", "thinking"} & body.keys()
    assert body["output_config"]["format"]["schema"]["additionalProperties"] is False
    for stop, passed in (("refusal", False), ("schema_enforcement_failed", False), ("end_turn", True)):
        rig.providers.stop = stop
        assert (await rig.tested("anthropic", CLAUDE))["result"]["passed"] is passed


async def test_openai_is_asked_not_to_store_anything(rig: Rig) -> None:
    await rig.connect("openai")
    await rig.tested("openai", "gpt-new-codex")
    _, path, body, _ = rig.providers.asked[-1]
    assert path == "/v1/responses" and body["store"] is False and body["text"]["format"]["strict"] is True


@pytest.mark.parametrize(
    ("status", "said"),
    [(401, "did not accept"), (429, "limiting"), (404, "does not offer"), (500, "problem")],
)
@pytest.mark.parametrize("provider", ["anthropic", "openai", "ollama_cloud"])
async def test_each_failure_is_told_in_plain_words(rig: Rig, provider: str, status: int, said: str) -> None:
    await rig.connect(provider)
    rig.providers.status = status
    answer = await rig.call("GET", f"/online/{provider}/models")
    assert answer.status_code == 502 and said in answer.json()["detail"] and KEY not in answer.text


async def test_turning_a_connection_off_stops_downloads_and_search(rig: Rig) -> None:
    for name, call in (
        ("model_downloads", ("POST", "/downloads", {"name": "qwen3:8b"})),
        ("model_search", ("GET", "/browse?source=ollama&q=llama", None)),
    ):
        assert (await rig.call(*call)).status_code == 200
        await rig.call("PUT", f"/connections/{name}", {"allowed": False})
        refused = await rig.call(*call)
        assert refused.status_code == 409 and "Turn it on in Settings" in refused.json()["detail"]


async def test_a_local_name_that_runs_in_the_cloud_needs_the_same_permission(
    tmp_path: Path, worker_db: Engine, models_db: Engine, migrator_engine: Engine
) -> None:
    assert remote_host({"name": "gpt-oss:120b-cloud"}) == "ollama.com"
    assert remote_host({"name": "a", "remote_host": "https://ollama.com:443"}) == "ollama.com"
    assert remote_host({"name": "qwen3:8b"}) is None
    from tests.test_model_profiles import activate

    activate(models_db, "gpt-oss:120b-cloud", "sha256:cccccc333333")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            tag = {"name": "gpt-oss:120b-cloud", "digest": "sha256:cccccc333333"}
            return httpx.Response(200, json={"models": [tag]})
        return httpx.Response(200, json={"version": "1"})

    settings = make_settings(tmp_path, online={"available": True}, connection_key="k")
    router = ModelRouter(settings, worker_db, httpx.MockTransport(handler))
    refused = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(refused.model, DisabledModelClient)
    ConnectionStore(models_db, settings).allow("ollama_cloud", True, "ada")
    allowed = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(allowed.model, OllamaClient) and allowed.model.external == "ollama.com"


def test_an_evaluation_never_uses_an_online_model(tmp_path: Path, models_db: Engine) -> None:
    settings = make_settings(
        tmp_path, online={"available": True}, connection_key="k", eval_lock=True, model={"digest": "sha256:1"}
    )
    with pytest.raises(NotAllowed, match="pinned for evaluation"):
        ConnectionStore(models_db, settings).allow("anthropic", True, "ada")


@pytest.mark.parametrize("output", [PlannerOutput, DiagnosticianOutput, AdviserOutput, NarratorOutput])
def test_every_schema_is_strict_for_a_provider(output: Any) -> None:
    def check(schema: Any) -> None:
        if isinstance(schema, list):
            for item in schema:
                check(item)
        elif isinstance(schema, dict):
            if isinstance(schema.get("properties"), dict):
                assert schema["additionalProperties"] is False
                assert set(schema["required"]) == set(schema["properties"])
                for inner in schema["properties"].values():
                    check(inner)
            assert not {"maxLength", "minItems", "maxItems", "pattern", "default"} & schema.keys()
            for key in ("$defs", "items", "anyOf"):
                check(list(schema[key].values()) if key == "$defs" and key in schema else schema.get(key))

    check(strict_schema(output.model_json_schema()))


class Running:
    def __init__(self) -> None:
        self.ended: int | None = None

    def poll(self) -> int | None:
        return self.ended

    def terminate(self) -> None:
        self.ended = 0


def test_an_installed_ollama_is_found_and_started_once(tmp_path: Path) -> None:
    program = tmp_path / "Programs/Ollama/ollama.exe"
    begun: list[tuple[list[str], dict[str, str]]] = []
    running = Running()

    def launch(command: list[str], environment: dict[str, str]) -> Running:
        begun.append((command, environment))
        return running

    held = {"LOCALAPPDATA": str(tmp_path), "TRACER_DB__API_URL": "secret", "PATH": "x"}
    local = LocalOllama("http://127.0.0.1:11434", True, held, launch, lambda _: None)
    assert local.state(False) == "missing" and local.start() is False
    program.parent.mkdir(parents=True)
    program.touch()
    assert local.state(False) == "stopped"
    assert local.start() and local.start() and len(begun) == 1
    command, environment = begun[0]
    assert command == [str(program), "serve"] and environment["OLLAMA_HOST"] == "127.0.0.1:11434"
    assert "TRACER_DB__API_URL" not in environment
    assert local.state(False) == "starting" and local.state(True) == "running"
    running.ended = 1
    assert local.state(False) == "stopped" and local.start() and len(begun) == 2
    assert LocalOllama("http://ollama:11434", True, held, launch).start() is False
    assert LocalOllama("http://127.0.0.1:11434", False, held, launch).start() is False


def test_the_ollama_that_comes_with_the_app_steps_in_when_none_is_installed(tmp_path: Path) -> None:
    own, theirs = tmp_path / "app/ollama.exe", tmp_path / "Programs/Ollama/ollama.exe"
    begun: list[tuple[list[str], dict[str, str]]] = []
    running = Running()

    def launch(command: list[str], environment: dict[str, str]) -> Running:
        begun.append((command, environment))
        return running

    held = {"LOCALAPPDATA": str(tmp_path)}
    local = LocalOllama("http://127.0.0.1:11434", True, held, launch, lambda _: None, own)
    assert local.state(False) == "missing"
    own.parent.mkdir()
    own.touch()
    assert local.start() and begun[0][0] == [str(own), "serve"] and begun[0][1]["OLLAMA_VULKAN"] == "1"
    local.stop()
    assert running.ended == 0
    theirs.parent.mkdir(parents=True)
    theirs.touch()
    assert local.start() and begun[1][0] == [str(theirs), "serve"] and "OLLAMA_VULKAN" not in begun[1][1]
