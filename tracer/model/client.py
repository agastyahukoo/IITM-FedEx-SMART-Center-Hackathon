import asyncio
import json
import ssl
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from tracer.common.settings import ModelConfig


class ModelUnavailable(Exception):
    pass


class ModelTimeout(ModelUnavailable):
    pass


class ModelDigestMismatch(Exception):
    pass


@dataclass
class ModelResult:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    seconds: float
    waited: float = 0.0
    thinking_tokens: int = 0
    speed: float | None = None


@dataclass
class ModelInfo:
    name: str
    digest: str
    server_version: str | None
    accepted_options: dict[str, Any]
    memory: dict[str, float] | None = None
    external: str | None = None


LIMITS = (
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
    "pattern",
    "format",
    "uniqueItems",
)


def strict_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [strict_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    if "$defs" in schema and "properties" not in schema:
        return {k: named(v) if k == "$defs" else strict_schema(v) for k, v in schema.items()}
    if "properties" in schema or schema.get("type") == "object":
        fields = named(schema.get("properties", {}))
        kept: dict[str, Any] = {"$defs": named(schema["$defs"])} if "$defs" in schema else {}
        if "description" in schema:
            kept["description"] = schema["description"]
        return kept | {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        }
    limits = ", ".join(f"{name} {schema[name]}" for name in LIMITS if name in schema)
    dropped = {*LIMITS, "default", "title", "examples"}
    rest = {k: strict_schema(v) for k, v in schema.items() if k not in dropped}
    if limits:
        rest["description"] = " ".join(filter(None, [str(rest.get("description", "")), f"({limits})"]))
    return rest


def named(schemas: dict[str, Any]) -> dict[str, Any]:
    return {name: strict_schema(inner) for name, inner in schemas.items()}


def with_schema(system: str, schema: dict[str, Any]) -> str:
    written = json.dumps(strict_schema(schema), separators=(",", ":"))
    return f"{system}\nReply with one JSON object and nothing else. It must match this JSON schema: {written}"


def only_json(text: str) -> str:
    first, last = text.find("{"), text.rfind("}")
    return text[first : last + 1] if 0 <= first < last else text


def remote_host(model: dict[str, Any]) -> str | None:
    host = model.get("remote_host") or ("ollama.com" if model.get("remote_model") else "")
    name = str(model.get("name", ""))
    if not host and (name.endswith("-cloud") or name.endswith(":cloud")):
        host = "ollama.com"
    return str(host).removeprefix("https://").partition("/")[0].partition(":")[0] or None


class ModelClient(Protocol):
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult: ...

    async def info(self) -> ModelInfo: ...


def unanswered(error: httpx.HTTPError) -> str:
    return str(error) or f"the model server closed the connection ({type(error).__name__})"


class OllamaClient:
    def __init__(
        self,
        config: ModelConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: ssl.SSLContext | bool = True,
        slots: asyncio.Semaphore | None = None,
    ) -> None:
        self.config = config
        self.slots = slots or asyncio.Semaphore(config.in_flight)
        self.client = httpx.AsyncClient(base_url=config.url, transport=transport, verify=verify)
        self.accepted: dict[str, Any] = {}
        self.external: str | None = None

    async def verify(self) -> ModelInfo:
        info = await self.info()
        if (
            not self.config.digest
            or not info.digest.endswith(self.config.digest.removeprefix("sha256:"))
            and info.digest != self.config.digest
        ):
            raise ModelDigestMismatch(
                f"model digest {info.digest!r} does not match configured {self.config.digest!r}"
            )
        return info

    async def info(self) -> ModelInfo:
        try:
            tags = await self.client.get("/api/tags", timeout=10)
            version = await self.client.get("/api/version", timeout=10)
            tags.raise_for_status()
        except httpx.HTTPError as error:
            raise ModelUnavailable(unanswered(error)) from error
        models = {m["name"]: m for m in tags.json().get("models", [])}
        found = models.get(self.config.name)
        if found is None:
            raise ModelUnavailable(f"model {self.config.name} is not installed")
        self.external = remote_host(found)
        return ModelInfo(
            self.config.name,
            str(found.get("digest", "")),
            version.json().get("version") if version.status_code == 200 else None,
            dict(self.accepted),
            await self.memory_used(),
            self.external,
        )

    async def memory_used(self) -> dict[str, float] | None:
        try:
            loaded = (await self.client.get("/api/ps", timeout=10)).json().get("models", [])
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        found = next((m for m in loaded if m.get("name") == self.config.name), None)
        if found is None:
            return None
        return {
            "model_memory_mb": round((count(found.get("size")) or 0) / 2**20, 1),
            "model_gpu_memory_mb": round((count(found.get("size_vram")) or 0) / 2**20, 1),
        }

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        options = {
            "seed": self.config.seed,
            "temperature": self.config.temperature,
            "num_ctx": self.config.num_ctx,
            "num_predict": max_output_tokens,
        }
        body: dict[str, Any] = {
            "model": self.config.name,
            "stream": False,
            "think": self.config.thinking,
            "format": schema,
            "options": options,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.external:
            body["messages"][0]["content"] = with_schema(system, schema)
            del body["format"]
        asked = time.monotonic()
        try:
            await asyncio.wait_for(self.slots.acquire(), max(1.0, timeout_s))
        except TimeoutError as error:
            raise ModelTimeout(f"no free model slot within {timeout_s:.0f} s") from error
        started = time.monotonic()
        left = timeout_s - (started - asked)
        try:
            response = await self.client.post("/api/chat", json=body, timeout=max(1.0, left))
            response.raise_for_status()
        except httpx.TimeoutException as error:
            raise ModelTimeout(f"no answer within {timeout_s:.0f} s") from error
        except httpx.HTTPError as error:
            raise ModelUnavailable(unanswered(error)) from error
        finally:
            self.slots.release()
        data = response.json()
        self.accepted = options
        said = str(data.get("message", {}).get("content", ""))
        return ModelResult(
            text=only_json(said) if self.external else said,
            input_tokens=count(data.get("prompt_eval_count")),
            output_tokens=count(data.get("eval_count")),
            seconds=time.monotonic() - started,
            waited=started - asked,
        )


def count(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


class DisabledModelClient:
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        raise ModelUnavailable("the model is disabled by configuration")

    async def info(self) -> ModelInfo:
        return ModelInfo("disabled", "none", None, {})
