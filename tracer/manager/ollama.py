import json
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from tracer.model.client import only_json, remote_host, with_schema

NOT_RUNNING = "Ollama is not running."


class OllamaError(Exception):
    pass


@dataclass(frozen=True)
class InstalledModel:
    name: str
    digest: str
    size_bytes: int
    modified_at: str
    family: str | None
    parameter_size: str | None
    quantisation: str | None
    remote: str | None = None


@dataclass(frozen=True)
class LoadedModel:
    size_bytes: int
    gpu_share: float


def unreachable(error: Exception) -> str:
    if isinstance(error, httpx.ConnectError):
        return NOT_RUNNING
    if isinstance(error, httpx.TimeoutException):
        return "Ollama did not answer in time. It may be loading a model."
    return friendly(error)


def friendly(error: object) -> str:
    text = str(error)
    lowered = text.lower()
    if any(marker in lowered for marker in ("proxyconnect", "proxy", "403", "forbidden")):
        return "The download proxy refused the request. The model host may not be on its allowlist."
    if any(
        marker in lowered
        for marker in ("no such host", "dial tcp", "connection refused", "timeout", "timed out")
    ):
        return "Ollama could not reach the model registry. Check the network and the egress proxy."
    if "not found" in lowered or "file does not exist" in lowered:
        return "The registry does not have a model with that name and tag."
    if "no space" in lowered:
        return "There is not enough free disk space for this model."
    return text[:240] or "The download failed for an unknown reason."


class OllamaAdmin:
    def __init__(
        self,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: ssl.SSLContext | bool = True,
    ) -> None:
        self.client = httpx.AsyncClient(
            base_url=base_url, transport=transport, verify=verify, timeout=httpx.Timeout(15, read=None)
        )

    async def get_json(self, path: str) -> dict[str, Any]:
        try:
            response = await self.client.get(path, timeout=10)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise OllamaError(unreachable(error)) from error
        data: dict[str, Any] = response.json()
        return data

    async def version(self) -> str | None:
        data = await self.get_json("/api/version")
        value = data.get("version")
        return str(value) if value else None

    async def installed(self) -> list[InstalledModel]:
        data = await self.get_json("/api/tags")
        found = []
        for item in data.get("models", []):
            details = item.get("details") or {}
            found.append(
                InstalledModel(
                    name=item["name"],
                    digest=str(item.get("digest", "")),
                    size_bytes=int(item.get("size", 0)),
                    modified_at=str(item.get("modified_at", "")),
                    family=details.get("family"),
                    parameter_size=details.get("parameter_size"),
                    quantisation=details.get("quantization_level"),
                    remote=remote_host(item),
                )
            )
        return found

    async def loaded(self) -> dict[str, LoadedModel]:
        """The models that hold memory now."""
        found = {}
        for item in (await self.get_json("/api/ps")).get("models") or []:
            size = int(item.get("size", 0))
            share = int(item.get("size_vram", 0)) / size if size else 0.0
            found[str(item.get("name", ""))] = LoadedModel(size, round(min(share, 1.0), 2))
        return found

    async def eject(self, name: str) -> None:
        """Give the memory of a model back. Ollama first finishes the answer it is writing."""
        try:
            response = await self.client.post(
                "/api/generate", json={"model": name, "keep_alive": 0}, timeout=30
            )
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise OllamaError(unreachable(error)) from error

    async def delete(self, name: str) -> None:
        try:
            response = await self.client.request("DELETE", "/api/delete", json={"model": name}, timeout=30)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise OllamaError(friendly(error)) from error

    async def pull(self, name: str) -> AsyncIterator[dict[str, Any]]:
        try:
            async with self.client.stream(
                "POST",
                "/api/pull",
                json={"model": name, "stream": True},
                timeout=httpx.Timeout(15, read=None),
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")
                    raise OllamaError(friendly(body or response.status_code))
                async for line in response.aiter_lines():
                    if line.strip():
                        event = json.loads(line)
                        if event.get("error"):
                            raise OllamaError(friendly(event["error"]))
                        yield event
        except httpx.HTTPError as error:
            raise OllamaError(unreachable(error)) from error

    async def chat(
        self,
        name: str,
        messages: list[dict[str, str]],
        schema: dict[str, Any] | None,
        timeout_s: float,
        remote: bool = False,
    ) -> dict[str, Any]:
        if schema is not None and remote:
            messages = [
                {**m, "content": with_schema(m["content"], schema)} if m["role"] == "system" else m
                for m in messages
            ]
        body: dict[str, Any] = {
            "model": name,
            "stream": False,
            "think": False,
            "messages": messages,
            "options": {"seed": 42, "temperature": 0.2, "num_ctx": 8192, "num_predict": 700},
        }
        if schema is not None and not remote:
            body["format"] = schema
        try:
            response = await self.client.post("/api/chat", json=body, timeout=timeout_s)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise OllamaError(unreachable(error)) from error
        data: dict[str, Any] = response.json()
        if remote and schema is not None and isinstance(data.get("message"), dict):
            data["message"]["content"] = only_json(str(data["message"].get("content", "")))
        return data
