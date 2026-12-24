import httpx
import pytest

from tracer.common.settings import ModelConfig
from tracer.model.client import ModelDigestMismatch, OllamaClient
from tracer.worker.main import verify_startup

DIGEST = "ab" * 32


def tags_body(digest: str) -> dict[str, object]:
    return {"models": [{"name": "qwen3:8b-q4_K_M", "digest": digest}]}


def client_with(handler: httpx.MockTransport, digest: str = f"sha256:{DIGEST}") -> OllamaClient:
    return OllamaClient(ModelConfig(digest=digest), transport=handler)


async def test_startup_retries_while_ollama_is_starting_then_verifies() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 4:
            raise httpx.ConnectError("not up yet")
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.9.6"})
        return httpx.Response(200, json=tags_body(DIGEST))

    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    await verify_startup(client_with(httpx.MockTransport(handler)), fake_sleep)
    assert delays == sorted(delays) and len(delays) >= 2 and delays[1] > delays[0]


async def test_startup_fails_fast_on_a_real_digest_mismatch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.9.6"})
        return httpx.Response(200, json=tags_body("cd" * 32))

    async def fake_sleep(seconds: float) -> None:
        raise AssertionError("must not retry on a mismatch")

    with pytest.raises(ModelDigestMismatch):
        await verify_startup(client_with(httpx.MockTransport(handler)), fake_sleep)


async def test_missing_model_is_retried_not_fatal() -> None:
    state = {"installed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.9.6"})
        state["installed"], was = True, state["installed"]
        return httpx.Response(200, json=tags_body(DIGEST) if was else {"models": []})

    async def fake_sleep(seconds: float) -> None:
        return None

    await verify_startup(client_with(httpx.MockTransport(handler)), fake_sleep)
    assert state["installed"]


async def test_startup_wait_is_bounded_when_the_model_never_answers() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    delays: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        delays.append(seconds)

    await verify_startup(client_with(httpx.MockTransport(handler)), fake_sleep, limit_s=60)
    assert 60 <= sum(delays) < 60 + 30 and len(delays) < 10
