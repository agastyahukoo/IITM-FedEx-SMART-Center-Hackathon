import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, text

from tests.helpers import make_settings
from tests.test_manager_service import AMPLE, TOKEN
from tests.test_model_profiles import base_deps, queue_run
from tests.test_online_models import ANSWER
from tracer.common.servers import Server, id_of
from tracer.common.settings import ModelConfig
from tracer.manager.app import create_app
from tracer.model.client import DisabledModelClient, ModelTimeout, ModelUnavailable
from tracer.model.server import ServerClient
from tracer.worker.profiles import ModelRouter

HERE = "http://127.0.0.1:8080"
SCHEMA = {"type": "object", "properties": {"a": {"type": "string", "maxLength": 5}}}


class FakeServer:
    """Answers the way llama-server and vLLM do."""

    def __init__(self, kind: str = "llamacpp") -> None:
        self.kind = kind
        self.size = 2_497_280_256
        self.context = 16384
        self.asked: list[dict[str, Any]] = []
        self.takes_schema = True
        self.status = 200
        self.reply = ANSWER

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/models":
            return httpx.Response(self.status, json=self.models() if self.status == 200 else self.error())
        if path == "/props" and self.kind == "llamacpp":
            held = {"default_generation_settings": {"n_ctx": self.context}, "total_slots": 2}
            return httpx.Response(200, json=held | {"build_info": "b7000-abc"})
        if path == "/version" and self.kind == "vllm":
            return httpx.Response(200, json={"version": "0.14.0"})
        if path != "/v1/chat/completions":
            return httpx.Response(404, json={"detail": "Not Found"})
        body = json.loads(request.content)
        self.asked.append(body | {"key": request.headers.get("authorization")})
        if "response_format" in body and not self.takes_schema:
            return httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
        usage = {"prompt_tokens": 100, "completion_tokens": 20}
        held = {"choices": [{"message": {"content": self.reply}}], "usage": usage}
        return httpx.Response(200, json=held | {"timings": {"predicted_per_second": 41.26}})

    def models(self) -> dict[str, Any]:
        if self.kind == "llamacpp":
            return {"data": [{"id": "/models/qwen3-8b.gguf", "meta": {"size": self.size, "n_params": 8}}]}
        entry = {"id": "Qwen/Qwen3-8B", "root": "Qwen/Qwen3-8B", "max_model_len": self.context, "created": 1}
        return {"data": [entry, {"id": "BAAI/bge-embed", "root": "x"}]}

    @staticmethod
    def error() -> dict[str, Any]:
        return {"error": {"message": "Loading model"}}

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def client(self, name: str, key: str = "") -> ServerClient:
        return ServerClient(Server(id_of(HERE), HERE), name, key, ModelConfig(), self.transport())


@pytest.mark.parametrize(
    ("kind", "name", "sent", "version", "together"),
    [
        ("llamacpp", "qwen3-8b.gguf", "/models/qwen3-8b.gguf", "llama.cpp b7000-abc", 2),
        ("vllm", "Qwen/Qwen3-8B", "Qwen/Qwen3-8B", "vLLM 0.14.0", 16),
    ],
)
async def test_each_server_is_recognised_and_held_to_the_schema(
    kind: str, name: str, sent: str, version: str, together: int
) -> None:
    fake = FakeServer(kind)
    client = fake.client(name, "sk-local")
    info = await client.info()
    assert info.server_version == version and info.external is None and info.digest.startswith(f"{kind}:")
    assert client.looked is not None and client.looked.together == together
    assert [m.name for m in client.looked.models] == [name]
    result = await client.complete("system", "user", SCHEMA, 700, 30)
    [asked] = fake.asked
    assert asked["model"] == sent and asked["max_tokens"] == 700 and asked["key"] == "Bearer sk-local"
    assert asked["chat_template_kwargs"] == {"enable_thinking": False}
    assert asked["response_format"]["json_schema"]["schema"] == SCHEMA
    assert (result.input_tokens, result.output_tokens, result.speed) == (100, 20, 41.26)


async def test_a_server_without_schemas_is_told_the_shape_instead_and_only_once() -> None:
    fake = FakeServer("other")
    fake.kind, fake.takes_schema = "plain", False
    fake.reply = f"<think>hm {{}}</think>```json\n{ANSWER}\n```"
    client = fake.client("Qwen/Qwen3-8B")
    for _ in range(2):
        assert (await client.complete("system", "user", SCHEMA, 700, 30)).text == ANSWER
    assert ["response_format" in a for a in fake.asked] == [True, False, False]
    assert (
        "chat_template_kwargs" not in fake.asked[0]
        and "JSON schema" in fake.asked[1]["messages"][0]["content"]
    )


async def test_another_model_under_the_same_name_needs_a_new_test() -> None:
    fake = FakeServer()
    first = (await fake.client("qwen3-8b.gguf").info()).digest
    fake.size += 1
    assert (await fake.client("qwen3-8b.gguf").info()).digest != first


async def test_what_goes_wrong_is_said_in_plain_words() -> None:
    fake = FakeServer()
    with pytest.raises(ModelUnavailable, match="is not loaded"):
        await fake.client("other.gguf").info()
    fake.status = 503
    with pytest.raises(ModelUnavailable, match="still loading"):
        await fake.client("qwen3-8b.gguf").info()
    fake.status = 401
    with pytest.raises(ModelUnavailable, match="did not accept the key"):
        await fake.client("qwen3-8b.gguf").info()

    def gone(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def slow(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("slow")
        return FakeServer().handler(request)

    server = Server(id_of(HERE), HERE)
    with pytest.raises(ModelUnavailable, match=r"No model server replies at http://127.0.0.1:8080"):
        await ServerClient(server, "x", "", ModelConfig(), httpx.MockTransport(gone)).info()
    with pytest.raises(ModelTimeout):
        late = ServerClient(server, "x", "", ModelConfig(), httpx.MockTransport(slow))
        await late.complete("s", "u", SCHEMA, 10, 30)


class Rig:
    def __init__(self, tmp_path: Path, engine: Engine, **settings: Any) -> None:
        self.fake = FakeServer()
        held = {"servers": {"addresses": [HERE], "custom": True}, "connection_key": "a key for tests"}
        self.settings = make_settings(tmp_path, **(held | settings))
        self.settings.manager.model_dir = tmp_path
        app = create_app(
            self.settings, engine, disk=lambda path: AMPLE, transports={"server": self.fake.transport()}
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://models")

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        return await self.client.request(method, path, headers=TOKEN, json=body)

    async def tested(self, name: str, provider: str) -> dict[str, Any]:
        job = (await self.call("POST", "/verifications", {"name": name, "provider": provider})).json()
        while (found := (await self.call("GET", f"/verifications/{job['verification_id']}")).json())[
            "state"
        ] == "running":
            pass
        return dict(found)


@pytest.fixture(autouse=True)
def clean(migrator_engine: Engine) -> None:
    with migrator_engine.begin() as connection:
        for table in ("allowed_domains", "model_servers", "connection_events", "connections"):
            connection.execute(text(f"delete from {table}"))


async def test_a_server_is_found_tested_activated_and_used(
    tmp_path: Path, models_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    rig = Rig(tmp_path, models_db)
    [server] = (await rig.call("GET", "/servers")).json()["servers"]
    assert server["kind"] == "llamacpp" and server["label"] == "llama.cpp" and server["state"] == "running"
    chosen = {"name": "qwen3-8b.gguf", "provider": server["server_id"]}
    assert (await rig.call("POST", "/active", chosen)).status_code == 409
    done = await rig.tested(**chosen)
    assert done["result"]["passed"] and done["result"]["tokens_per_second"] == 41.3
    assert [c["check_id"] for c in done["result"]["checks"]] == ["responds", "structured", "digest", "room"]
    active = (await rig.call("POST", "/active", chosen)).json()["active"]
    assert active["provider"] == server["server_id"] and active["ollama_version"] == "llama.cpp b7000-abc"
    router = ModelRouter(rig.settings, worker_db, transports={"server": rig.fake.transport()})
    deps = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert (await deps.model.complete("s", "u", SCHEMA, 100, 30)).text == ANSWER
    rig.fake.size += 1
    changed = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(changed.model, DisabledModelClient)


async def test_too_little_room_fails_the_test_and_says_which_option_to_set(
    tmp_path: Path, models_db: Engine
) -> None:
    rig = Rig(tmp_path, models_db)
    rig.fake.context = 2048
    done = await rig.tested("qwen3-8b.gguf", id_of(HERE))
    assert not done["result"]["passed"]
    assert "--ctx-size 16384 --parallel 2" in done["result"]["checks"][-1]["detail"]


async def test_servers_are_added_and_removed_in_the_app(tmp_path: Path, models_db: Engine) -> None:
    rig = Rig(tmp_path, models_db)
    refused = await rig.call("POST", "/servers", {"address": "https://llm.example.com"})
    assert refused.status_code == 409 and "Network access" in refused.json()["detail"]
    assert (await rig.call("POST", "/servers", {"address": "http://llm.example.com"})).status_code == 422
    allowed = (await rig.call("POST", "/network", {"domain": "llm.example.com"})).json()
    assert [d["domain"] for d in allowed["domains"]] == ["llm.example.com"]
    added = (
        await rig.call("POST", "/servers", {"address": "https://llm.example.com", "key": "k" * 20})
    ).json()
    [_, own] = added["servers"]
    assert own["server_id"] == added["server_id"] and own["outside"] == "llm.example.com"
    assert "k" * 20 not in json.dumps(added) and own["key_hint"] == "kkkk"
    left = (await rig.call("DELETE", f"/servers/{added['server_id']}")).json()["servers"]
    assert [s["server_id"] for s in left] == [id_of(HERE)]


async def test_an_installation_can_fix_its_servers(tmp_path: Path, models_db: Engine) -> None:
    rig = Rig(tmp_path, models_db, servers={"addresses": [HERE]})
    refused = await rig.call("POST", "/servers", {"address": "http://127.0.0.1:9999"})
    assert refused.status_code == 409 and "fixed" in refused.json()["detail"]
