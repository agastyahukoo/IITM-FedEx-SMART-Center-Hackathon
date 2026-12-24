import json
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


@dataclass
class ModelInfo:
    name: str
    digest: str
    server_version: str | None
    accepted_options: dict[str, Any]
    memory: dict[str, float] | None = None


class ModelClient(Protocol):
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult: ...

    async def info(self) -> ModelInfo: ...


def unanswered(error: httpx.HTTPError) -> str:
    return str(error) or f"the model server closed the connection ({type(error).__name__})"


class OllamaClient:
    def __init__(self, config: ModelConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self.client = httpx.AsyncClient(base_url=config.url, transport=transport)
        self.accepted: dict[str, Any] = {}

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
        return ModelInfo(
            self.config.name,
            str(found.get("digest", "")),
            version.json().get("version") if version.status_code == 200 else None,
            dict(self.accepted),
            await self.memory_used(),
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
        body = {
            "model": self.config.name,
            "stream": False,
            "think": self.config.thinking,
            "format": schema,
            "options": options,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        started = time.monotonic()
        try:
            response = await self.client.post("/api/chat", json=body, timeout=max(1.0, timeout_s))
            response.raise_for_status()
        except httpx.TimeoutException as error:
            raise ModelTimeout(f"no answer within {timeout_s:.0f} s") from error
        except httpx.HTTPError as error:
            raise ModelUnavailable(unanswered(error)) from error
        data = response.json()
        self.accepted = options
        return ModelResult(
            text=data.get("message", {}).get("content", ""),
            input_tokens=count(data.get("prompt_eval_count")),
            output_tokens=count(data.get("eval_count")),
            seconds=time.monotonic() - started,
        )


def count(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, indent=1, default=str)


class DisabledModelClient:
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        raise ModelUnavailable("the model is disabled by configuration")

    async def info(self) -> ModelInfo:
        return ModelInfo("disabled", "none", None, {})
