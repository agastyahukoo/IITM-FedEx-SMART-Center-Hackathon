import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from tracer.manager.ollama import OllamaAdmin
from tracer.model.client import ModelInfo, ModelResult, ModelUnavailable


class ScriptedModelClient:
    def __init__(self, replies: list[dict[str, Any] | str] | None = None, unavailable: bool = False) -> None:
        self.replies = list(replies or [])
        self.unavailable = unavailable
        self.calls: list[tuple[str, str]] = []

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        self.calls.append((system, user))
        if self.unavailable or not self.replies:
            raise ModelUnavailable("scripted client has no reply")
        reply = self.replies.pop(0)
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return ModelResult(content, 100, 50, 0.1)

    async def info(self) -> ModelInfo:
        return ModelInfo("scripted", "sha256:scripted", None, {})


ROLE_MARKERS = {
    "help choose what to read next": "planner",
    "write small claims": "diagnostician",
    "review the draft advice": "adviser",
    "choose and order the validated claims": "narrator",
    "could not establish a cause": "lead",
    "answer the engineer's question": "answer",
    "did not match the schema": "repair",
}


class RoleScriptedClient(ScriptedModelClient):
    def __init__(self, replies: dict[str, list[dict[str, Any] | str]]) -> None:
        super().__init__()
        self.by_role = {k: list(v) for k, v in replies.items()}
        self.roles: list[str] = []

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        self.calls.append((system, user))
        role = next(r for marker, r in ROLE_MARKERS.items() if marker in user)
        self.roles.append(role)
        queue = self.by_role.get(role, [])
        if not queue:
            raise ModelUnavailable(f"no scripted reply for {role}")
        reply = queue.pop(0)
        return ModelResult(reply if isinstance(reply, str) else json.dumps(reply), 100, 50, 0.1)


class PullStream(httpx.AsyncByteStream):
    def __init__(self, events: list[dict[str, Any]], pause_s: float = 0.0) -> None:
        self.events = events
        self.pause_s = pause_s

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for event in self.events:
            if self.pause_s:
                await asyncio.sleep(self.pause_s)
            yield (json.dumps(event) + "\n").encode()


class FakeOllama:
    def __init__(self, installed: dict[str, str] | None = None) -> None:
        self.installed = installed if installed is not None else {}
        self.pull_events: list[dict[str, Any]] = [
            {"status": "pulling manifest"},
            {"status": "pulling aaaa", "digest": "aaaa", "total": 1000, "completed": 250},
            {"status": "pulling aaaa", "digest": "aaaa", "total": 1000, "completed": 1000},
            {"status": "verifying sha256 digest"},
            {"status": "success"},
        ]
        self.pause_s = 0.0
        self.structured_reply: str | None = None
        self.deleted: list[str] = []
        self.loaded: list[str] = []

    def valid_reply(self) -> str:
        return json.dumps(
            {
                "claims": [
                    {
                        "subject": "table",
                        "relation": "caused",
                        "object": "failure",
                        "kind": "inferred",
                        "supporting_ids": ["E1", "E2"],
                    }
                ],
                "open_questions": [],
                "proposed_grade": "Medium",
            }
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.9.6"})
        if path == "/api/tags":
            models = [
                {"name": name, "digest": digest, "size": 5_000_000_000, "modified_at": "2026-12-14T09:00:00Z"}
                for name, digest in self.installed.items()
            ]
            return httpx.Response(200, json={"models": models})
        if path == "/api/pull":
            name = json.loads(request.content)["model"]
            self.installed[name] = "sha256:" + hashlib.sha256(name.encode()).hexdigest()
            return httpx.Response(200, stream=PullStream(self.pull_events, self.pause_s))
        if path == "/api/ps":
            held = [{"name": n, "size": 6_000_000_000, "size_vram": 4_500_000_000} for n in self.loaded]
            return httpx.Response(200, json={"models": held})
        if path == "/api/generate":
            asked = json.loads(request.content)
            if asked.get("keep_alive") == 0:
                self.loaded.remove(asked["model"])
            return httpx.Response(200, json={"done": True})
        if path == "/api/delete":
            name = json.loads(request.content)["model"]
            self.deleted.append(name)
            self.installed.pop(name, None)
            return httpx.Response(200)
        if path == "/api/chat":
            body = json.loads(request.content)
            if "format" in body:
                content = self.structured_reply if self.structured_reply is not None else self.valid_reply()
                return httpx.Response(
                    200,
                    json={"message": {"content": content}, "eval_count": 120, "eval_duration": 4_000_000_000},
                )
            return httpx.Response(200, json={"message": {"content": "ready"}})
        return httpx.Response(404)

    def admin(self) -> OllamaAdmin:
        return OllamaAdmin("http://ollama", httpx.MockTransport(self.handler))
