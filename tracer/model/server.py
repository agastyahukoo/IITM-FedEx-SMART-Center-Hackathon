"""One client for every server that speaks the OpenAI chat API: llama.cpp, vLLM, LM Studio, SGLang and others.

llama.cpp and vLLM are recognised by what they answer, because each has options worth using: both can hold a
model to a JSON schema and switch its thinking off, and both say how much text they can take in.
"""

import asyncio
import hashlib
import json
import re
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from tracer.common.servers import Server
from tracer.common.settings import ModelConfig
from tracer.model.client import (
    ModelDigestMismatch,
    ModelInfo,
    ModelResult,
    ModelTimeout,
    ModelUnavailable,
    count,
    only_json,
    with_schema,
)

Kind = Literal["llamacpp", "vllm", "other"]
LABELS: dict[Kind, str] = {"llamacpp": "llama.cpp", "vllm": "vLLM", "other": "Model server"}
USABLE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\-]{0,200}")
OTHER_WORK = re.compile(r"embed|rerank|whisper|tts", re.I)
SAME = ("n_params", "size", "n_vocab", "n_embd", "n_ctx_train", "ftype")
PROBE_S = 4.0
MOST_TOGETHER = {"llamacpp": 4, "vllm": 16, "other": 1}


@dataclass
class ServedModel:
    """One model as its server describes it. The fingerprint changes when another model takes its name."""

    name: str
    sent_as: str
    fingerprint: str
    context: int | None = None


@dataclass
class Look:
    """What a server said about itself."""

    kind: Kind = "other"
    version: str | None = None
    models: list[ServedModel] = field(default_factory=list)
    together: int = 1
    loading: bool = False


def tidy_name(kind: Kind, identifier: str) -> str | None:
    """llama.cpp names a model by its file path unless it has an alias; the file name says enough."""
    name = re.split(r"[/\\]", identifier)[-1] if kind == "llamacpp" else identifier
    return name if USABLE_NAME.fullmatch(name) else None


def fingerprint(kind: Kind, entry: dict[str, Any]) -> str:
    meta = entry.get("meta") or {}
    said = {k: meta[k] for k in SAME if k in meta} | {"root": entry.get("root"), "id": entry.get("id")}
    digest = hashlib.sha256(json.dumps(said, sort_keys=True, default=str).encode()).hexdigest()
    return f"{kind}:{digest[:24]}"


def refusal(status: int, said: str) -> ModelUnavailable:
    if status in {401, 403}:
        return ModelUnavailable("The model server did not accept the key.")
    if status == 404:
        return ModelUnavailable("The model server does not offer this model.")
    if status == 503:
        return ModelUnavailable("The model server is still loading its model.")
    return ModelUnavailable(f"The model server refused the request (status {status}). {said}".strip())


def reason_of(response: httpx.Response) -> str:
    try:
        held = response.json()
        error = held.get("error", held) if isinstance(held, dict) else {}
        found = error.get("message") if isinstance(error, dict) else error
    except ValueError:
        found = None
    return str(found or "")[:300]


class ServerClient:
    def __init__(
        self,
        server: Server,
        name: str,
        key: str,
        config: ModelConfig,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: ssl.SSLContext | bool = True,
        digest: str = "",
    ) -> None:
        self.server = server
        self.name = name
        self.config = config
        self.digest = digest
        self.looked: Look | None = None
        self.in_prompt = False
        self.client = httpx.AsyncClient(
            base_url=server.address,
            transport=transport,
            verify=verify,
            headers={"authorization": f"Bearer {key}"} if key else {},
        )

    async def get(self, path: str) -> httpx.Response | None:
        try:
            return await self.client.get(path, timeout=PROBE_S)
        except httpx.HTTPError:
            return None

    async def look(self) -> Look:
        """Ask the server what it is and which models it holds."""
        listed, props, version = await asyncio.gather(
            self.get("/v1/models"), self.get("/props"), self.get("/version")
        )
        if listed is None:
            raise ModelUnavailable(f"No model server replies at {self.server.address}.")
        found = Look()
        about = body_of(props)
        if about.get("build_info") or "default_generation_settings" in about:
            found.kind, found.version = "llamacpp", str(about.get("build_info") or "") or None
            found.together = count(about.get("total_slots")) or 1
        elif told := body_of(version).get("version"):
            found.kind, found.version = "vllm", str(told)
            found.together = MOST_TOGETHER["vllm"]
        if listed.status_code == 503:
            found.loading = True
            self.looked = found
            return found
        if listed.status_code >= 400:
            raise refusal(listed.status_code, reason_of(listed))
        entries = body_of(listed).get("data")
        if not isinstance(entries, list):
            raise ModelUnavailable(f"{self.server.address} replies, but not as a model server.")
        room = count((about.get("default_generation_settings") or {}).get("n_ctx"))
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("id") or OTHER_WORK.search(str(entry["id"])):
                continue
            name = tidy_name(found.kind, str(entry["id"]))
            context = count(entry.get("max_model_len")) or (room if len(entries) == 1 else None)
            if name:
                found.models.append(
                    ServedModel(name, str(entry["id"]), fingerprint(found.kind, entry), context)
                )
        found.together = min(found.together, MOST_TOGETHER[found.kind])
        self.looked = found
        return found

    async def served(self) -> tuple[Look, ServedModel]:
        found = await self.look()
        if found.loading:
            raise ModelUnavailable("The model server is still loading its model.")
        model = next((m for m in found.models if m.name == self.name), None)
        if model is None:
            raise ModelUnavailable(f"{self.name} is not loaded in the server at {self.server.address}.")
        return found, model

    async def info(self) -> ModelInfo:
        found, model = await self.served()
        said = " ".join(filter(None, (LABELS[found.kind], found.version)))
        return ModelInfo(self.name, model.fingerprint, said, {}, external=self.server.outside)

    async def verify(self) -> ModelInfo:
        info = await self.info()
        if self.digest and info.digest != self.digest:
            raise ModelDigestMismatch(
                f"The server at {self.server.address} now holds a different model as {self.name}. Test it again."
            )
        return info

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        started = time.monotonic()
        if self.looked is None:
            await self.look()
        assert self.looked is not None
        kind = self.looked.kind
        sent_as = next((m.sent_as for m in self.looked.models if m.name == self.name), self.name)
        body: dict[str, Any] = {
            "model": sent_as,
            "stream": False,
            "seed": self.config.seed,
            "temperature": self.config.temperature,
            "max_tokens": max_output_tokens,
        }
        if kind != "other":
            body["chat_template_kwargs"] = {"enable_thinking": self.config.thinking}
        response = None
        for _ in range(2):
            self.shape(body, system, user, schema)
            left = timeout_s - (time.monotonic() - started)
            response = await self.post(body, left, timeout_s)
            if response.status_code not in {400, 422} or self.in_prompt:
                break
            self.in_prompt = True
        assert response is not None
        if response.status_code >= 400:
            raise refusal(response.status_code, reason_of(response))
        return self.read(body_of(response), time.monotonic() - started)

    def shape(self, body: dict[str, Any], system: str, user: str, schema: dict[str, Any]) -> None:
        """Hold the model to the schema, or only describe it to a server that cannot."""
        asked = with_schema(system, schema) if self.in_prompt else system
        body["messages"] = [{"role": "system", "content": asked}, {"role": "user", "content": user}]
        if self.in_prompt:
            body.pop("response_format", None)
        else:
            held = {"name": "answer", "strict": True, "schema": schema}
            body["response_format"] = {"type": "json_schema", "json_schema": held}

    async def post(self, body: dict[str, Any], left: float, timeout_s: float) -> httpx.Response:
        try:
            return await self.client.post("/v1/chat/completions", json=body, timeout=max(1.0, left))
        except httpx.TimeoutException as error:
            raise ModelTimeout(f"no answer within {timeout_s:.0f} s") from error
        except httpx.HTTPError as error:
            raise ModelUnavailable(
                f"The model server at {self.server.address} closed the connection."
            ) from error

    def read(self, data: dict[str, Any], seconds: float) -> ModelResult:
        choices = data.get("choices") or [{}]
        said = str((choices[0].get("message") or {}).get("content") or "")
        usage = data.get("usage") or {}
        speed = (data.get("timings") or {}).get("predicted_per_second")
        details = usage.get("completion_tokens_details") or {}
        return ModelResult(
            text=only_json(said.rpartition("</think>")[2]),
            input_tokens=count(usage.get("prompt_tokens")),
            output_tokens=count(usage.get("completion_tokens")),
            seconds=seconds,
            thinking_tokens=count(details.get("reasoning_tokens")) or 0,
            speed=float(speed) if isinstance(speed, int | float) else None,
        )


def body_of(response: httpx.Response | None) -> dict[str, Any]:
    if response is None or response.status_code >= 400:
        return {}
    try:
        held = response.json()
    except ValueError:
        return {}
    return held if isinstance(held, dict) else {}
