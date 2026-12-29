import asyncio
import re
import time
from typing import Any

import anthropic
import httpx
import httpx2

from tracer.common.settings import OnlineConfig
from tracer.model.client import (
    ModelClient,
    ModelInfo,
    ModelResult,
    ModelTimeout,
    ModelUnavailable,
    count,
    only_json,
    strict_schema,
    with_schema,
)

HOSTS = {
    "anthropic": "https://api.anthropic.com",
    "openai": "https://api.openai.com",
    "ollama_cloud": "https://ollama.com",
}
WRITES = re.compile(r"^(?:gpt-|o\d|codex|chatgpt)")
OTHER_WORK = re.compile(r"audio|realtime|image|tts|transcribe|search|embed|instruct|moderation|live")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
REFUSED = "The provider declined to answer this request."


class KeyRefused(ModelUnavailable):
    pass


def digest_of(provider: str) -> str:
    return f"online:{provider}"


def refusal(status: int, company: str) -> ModelUnavailable:
    if status in {401, 403}:
        return KeyRefused(f"{company} did not accept the saved key, or the key may not use this model.")
    if status == 402:
        return ModelUnavailable(f"{company} reports that the account has no credit left.")
    if status == 404:
        return ModelUnavailable(f"{company} does not offer this model to your account.")
    if status == 429:
        return ModelUnavailable(f"{company} is limiting requests, or the account has no credit left.")
    if status >= 500:
        return ModelUnavailable(f"{company} has a problem of its own at the moment (status {status}).")
    return ModelUnavailable(f"{company} refused the request (status {status}).")


class AnthropicClient:
    external = "api.anthropic.com"

    def __init__(
        self, name: str, key: str, config: OnlineConfig, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.name = name
        self.config = config
        self.stood_in: set[str] = set()
        http = anthropic.DefaultAsyncHttpxClient(transport=transport) if transport is not None else None
        self.client = anthropic.AsyncAnthropic(
            api_key=key, base_url=HOSTS["anthropic"], max_retries=1, http_client=http
        )

    def failure(self, error: anthropic.APIError, timeout_s: float) -> ModelUnavailable:
        if isinstance(error, anthropic.APITimeoutError):
            return ModelTimeout(f"no answer within {timeout_s:.0f} s")
        if isinstance(error, anthropic.APIStatusError):
            return refusal(error.status_code, "Anthropic")
        return ModelUnavailable("Anthropic could not be reached. Check the internet connection.")

    async def models(self) -> list[dict[str, Any]]:
        try:
            page = await self.client.models.list(limit=100, timeout=20)
        except anthropic.APIError as error:
            raise self.failure(error, 20) from error
        return [{"name": m.id, "display": m.display_name} for m in page.data]

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        started = time.monotonic()
        wanted: dict[str, Any] = {"fallbacks": "default", "betas": [FALLBACK_BETA]}
        if "haiku" in self.name:
            wanted = {}
        try:
            reply = await self.client.beta.messages.create(
                model=self.name,
                max_tokens=max_output_tokens + self.config.thinking_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={
                    "effort": self.config.effort,
                    "format": {"type": "json_schema", "schema": strict_schema(schema)},
                },
                timeout=max(1.0, timeout_s),
                **wanted,
            )
        except anthropic.APIError as error:
            raise self.failure(error, timeout_s) from error
        if reply.stop_reason == "refusal":
            raise ModelUnavailable(REFUSED)
        if reply.model != self.name:
            self.stood_in.add(str(reply.model))
        usage = reply.usage
        details = getattr(usage, "output_tokens_details", None)
        return ModelResult(
            text=""
            if reply.stop_reason == "schema_enforcement_failed"
            else "".join(block.text for block in reply.content if block.type == "text"),
            input_tokens=usage.input_tokens
            + (usage.cache_read_input_tokens or 0)
            + (usage.cache_creation_input_tokens or 0),
            output_tokens=usage.output_tokens,
            seconds=time.monotonic() - started,
            thinking_tokens=count(getattr(details, "thinking_tokens", None)) or 0,
        )

    async def info(self) -> ModelInfo:
        note = f"some replies came from {', '.join(sorted(self.stood_in))}" if self.stood_in else None
        return ModelInfo(self.name, digest_of("anthropic"), note, {}, external=self.external)


class HttpProvider:
    provider = ""
    company = ""
    external = ""

    def __init__(
        self, name: str, key: str, config: OnlineConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.name = name
        self.config = config
        self.client = httpx.AsyncClient(
            base_url=HOSTS[self.provider], transport=transport, headers={"authorization": f"Bearer {key}"}
        )

    async def ask(self, method: str, path: str, timeout_s: float, body: Any = None) -> dict[str, Any]:
        try:
            response = await self.client.request(method, path, json=body, timeout=max(1.0, timeout_s))
        except httpx.TimeoutException as error:
            raise ModelTimeout(f"no answer within {timeout_s:.0f} s") from error
        except httpx.HTTPError as error:
            raise ModelUnavailable(
                f"{self.company} could not be reached. Check the internet connection."
            ) from error
        if response.status_code >= 400:
            raise refusal(response.status_code, self.company)
        try:
            data = response.json()
        except ValueError as error:
            raise ModelUnavailable(f"{self.company} sent an answer that cannot be read.") from error
        return data if isinstance(data, dict) else {}

    async def info(self) -> ModelInfo:
        return ModelInfo(self.name, digest_of(self.provider), None, {}, external=self.external)


class OpenAIClient(HttpProvider):
    provider = "openai"
    company = "OpenAI"
    external = "api.openai.com"

    async def models(self) -> list[dict[str, Any]]:
        found = (await self.ask("GET", "/v1/models", 20)).get("data") or []
        usable = [
            m for m in found if WRITES.search(str(m.get("id"))) and not OTHER_WORK.search(str(m.get("id")))
        ]
        usable.sort(key=lambda m: (-(count(m.get("created")) or 0), str(m["id"])))
        return [{"name": str(m["id"]), "display": str(m["id"])} for m in usable]

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        started = time.monotonic()
        body = {
            "model": self.name,
            "store": False,
            "instructions": system,
            "input": user,
            "max_output_tokens": max_output_tokens + self.config.thinking_tokens,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "answer",
                    "strict": True,
                    "schema": strict_schema(schema),
                }
            },
        }
        data = await self.ask("POST", "/v1/responses", timeout_s, body)
        parts = [
            part
            for item in data.get("output") or []
            if item.get("type") == "message"
            for part in item.get("content") or []
        ]
        if any(part.get("type") == "refusal" for part in parts):
            raise ModelUnavailable(REFUSED)
        usage = data.get("usage") or {}
        return ModelResult(
            text="".join(str(part.get("text", "")) for part in parts if part.get("type") == "output_text"),
            input_tokens=count(usage.get("input_tokens")),
            output_tokens=count(usage.get("output_tokens")),
            seconds=time.monotonic() - started,
            thinking_tokens=count((usage.get("output_tokens_details") or {}).get("reasoning_tokens")) or 0,
        )


class OllamaCloudClient(HttpProvider):
    provider = "ollama_cloud"
    company = "Ollama Cloud"
    external = "ollama.com"

    async def models(self) -> list[dict[str, Any]]:
        found = (await self.ask("GET", "/api/tags", 20)).get("models") or []
        return [{"name": str(m["name"]), "display": str(m["name"])} for m in found if m.get("name")]

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        started = time.monotonic()
        body = {
            "model": self.name,
            "stream": False,
            "options": {"num_predict": max_output_tokens + self.config.thinking_tokens},
            "messages": [
                {"role": "system", "content": with_schema(system, schema)},
                {"role": "user", "content": user},
            ],
        }
        data = await self.ask("POST", "/api/chat", timeout_s, body)
        return ModelResult(
            text=only_json(str((data.get("message") or {}).get("content", ""))),
            input_tokens=count(data.get("prompt_eval_count")),
            output_tokens=count(data.get("eval_count")),
            seconds=time.monotonic() - started,
        )


OnlineClient = AnthropicClient | OpenAIClient | OllamaCloudClient


def online_client(
    provider: str, name: str, key: str, config: OnlineConfig, transports: dict[str, Any] | None = None
) -> OnlineClient:
    transport = (transports or {}).get(provider)
    if provider == "anthropic":
        return AnthropicClient(name, key, config, transport)
    if provider == "openai":
        return OpenAIClient(name, key, config, transport)
    if provider == "ollama_cloud":
        return OllamaCloudClient(name, key, config, transport)
    raise ModelUnavailable(f"unknown provider {provider}")


class Queued:
    def __init__(self, client: OnlineClient, slots: asyncio.Semaphore) -> None:
        self.client = client
        self.slots = slots

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        asked = time.monotonic()
        try:
            await asyncio.wait_for(self.slots.acquire(), max(1.0, timeout_s))
        except TimeoutError as error:
            raise ModelTimeout(f"no free model slot within {timeout_s:.0f} s") from error
        waited = time.monotonic() - asked
        try:
            result = await self.client.complete(system, user, schema, max_output_tokens, timeout_s - waited)
        finally:
            self.slots.release()
        result.waited = waited
        return result

    async def info(self) -> ModelInfo:
        return await self.client.info()


def queued(client: OnlineClient, slots: asyncio.Semaphore) -> ModelClient:
    return Queued(client, slots)
