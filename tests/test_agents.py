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
from tracer.manager.agents import AGENTS, Agent, Ran
from tracer.manager.app import create_app
from tracer.model.client import DisabledModelClient, ModelTimeout, ModelUnavailable
from tracer.worker.profiles import ModelRouter

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}}


class FakePrograms:
    """Stands in for the installed claude and codex programs."""

    def __init__(self, signed_in: bool = True) -> None:
        self.signed_in = signed_in
        self.started: list[tuple[list[str], str, dict[str, str]]] = []
        self.slow = False

    async def run(
        self, command: list[str], given: str, folder: Path, environment: dict[str, str], limit_s: float
    ) -> Ran:
        self.started.append((command, given, environment))
        if self.slow:
            raise TimeoutError
        if command[1:] == ["--version"]:
            return Ran(0, "2.1.358 (Claude Code)\n" if "claude" in command[0] else "codex-cli 0.180.0\n", "")
        if "status" in command:
            return Ran(0 if self.signed_in else 1, "", "")
        if not self.signed_in:
            return Ran(1, "", "Error: Not logged in. Run `codex login`.")
        if "claude" in command[0]:
            usage = {"input_tokens": 2, "cache_creation_input_tokens": 98, "output_tokens": 20}
            told = {"is_error": False, "structured_output": json.loads(ANSWER), "result": "x", "usage": usage}
            return Ran(0, json.dumps(told), "")
        Path(command[command.index("-o") + 1]).write_text(ANSWER)
        event = {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}}
        return Ran(0, f"noise\n{json.dumps(event)}\n", "")

    def agents(self) -> dict[str, Agent]:
        environment = {"HOME": "/home/ada", "PATH": "/bin", "TRACER_SESSION_SECRET": "s", "PGPASSWORD": "p"}
        return {k: Agent(v, environment, self.run, lambda p: f"/opt/{p}") for k, v in AGENTS.items()}


@pytest.mark.parametrize("provider", sorted(AGENTS))
async def test_an_assistant_answers_without_tools_or_tracers_secrets(provider: str) -> None:
    programs = FakePrograms()
    agent = programs.agents()[provider]
    result = await agent.complete("sonnet", "be exact", "masked evidence", SCHEMA, 60)
    assert json.loads(result.text) == json.loads(ANSWER)
    assert (result.input_tokens, result.output_tokens) == (100, 20)
    [(command, given, environment)] = programs.started
    assert "masked evidence" in given and not any("masked evidence" in word for word in command)
    assert set(environment) == {"HOME", "PATH"}
    if provider == "claude_code":
        assert command[command.index("--tools") + 1] == "" and "--safe-mode" in command
    else:
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert "features.shell_tool=false" in command and "--ignore-user-config" in command


@pytest.mark.parametrize("provider", sorted(AGENTS))
async def test_state_and_problems_are_said_plainly(provider: str) -> None:
    programs = FakePrograms(signed_in=False)
    agent = programs.agents()[provider]
    state = await agent.state()
    assert state["installed"] and not state["signed_in"] and state["version"][0].isdigit()
    with pytest.raises(ModelUnavailable, match="is not signed in"):
        await agent.complete("sonnet", "s", "u", SCHEMA, 60)
    programs.slow = True
    with pytest.raises(ModelTimeout):
        await agent.complete("sonnet", "s", "u", SCHEMA, 60)
    missing = Agent(AGENTS[provider], {"HOME": "/nowhere"}, programs.run, lambda p: None)
    assert (await missing.state())["installed"] is False
    with pytest.raises(ModelUnavailable, match="is not installed"):
        await missing.complete("sonnet", "s", "u", SCHEMA, 60)


async def test_an_assistant_is_allowed_tested_activated_and_used_through_the_manager(
    tmp_path: Path, models_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    with migrator_engine.begin() as connection:
        connection.execute(text("delete from connections"))
    programs = FakePrograms()
    settings = make_settings(tmp_path, manager={"agents": True})
    settings.manager.model_dir = tmp_path
    app = create_app(settings, models_db, disk=lambda path: AMPLE, agents=programs.agents())
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://models", headers=TOKEN)

    async def tested() -> dict[str, Any]:
        job = (await client.post("/verifications", json=chosen)).json()["verification_id"]
        while (found := (await client.get(f"/verifications/{job}")).json())["state"] == "running":
            pass
        return dict(found)

    chosen = {"name": "sonnet", "provider": "claude_code"}
    [claude, codex] = (await client.get("/agents")).json()["agents"]
    assert claude["signed_in"] and not claude["allowed"] and codex["label"] == "Codex"
    assert "Turn it on in Settings" in (await tested())["error"]
    await client.put("/connections/claude_code", json={"allowed": True})
    assert (await tested())["result"]["passed"]
    assert (await client.post("/active", json=chosen)).status_code == 200
    router = ModelRouter(settings, worker_db, transports={"relay": transport})
    deps = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert json.loads((await deps.model.complete("s", "u", SCHEMA, 100, 30)).text) == json.loads(ANSWER)
    assert (await deps.model.info()).external == "api.anthropic.com"
    await client.put("/connections/claude_code", json={"allowed": False})
    with pytest.raises(ModelUnavailable, match="not allowed"):
        await deps.model.complete("s", "u", SCHEMA, 100, 30)
    stopped = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(stopped.model, DisabledModelClient)


async def test_assistants_are_only_for_the_app_on_your_own_computer(
    tmp_path: Path, models_db: Engine
) -> None:
    settings = make_settings(tmp_path)
    settings.manager.model_dir = tmp_path
    app = create_app(settings, models_db, disk=lambda path: AMPLE, agents=FakePrograms().agents())
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://m", headers=TOKEN)
    assert (await client.get("/agents")).json() == {"agents": []}
    refused = await client.put("/connections/codex", json={"allowed": True})
    assert refused.status_code == 409 and "your own computer" in refused.json()["detail"]
