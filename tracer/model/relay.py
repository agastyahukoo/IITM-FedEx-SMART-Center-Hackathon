"""Asks the model manager to put a question to Claude Code or Codex, which only the manager may start."""

from typing import Any

import httpx

from tracer.common.settings import Settings
from tracer.common.transport import client_tls
from tracer.model.client import ModelInfo, ModelResult, ModelTimeout, ModelUnavailable


class RelayClient:
    def __init__(
        self,
        settings: Settings,
        provider: str,
        name: str,
        host: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.provider = provider
        self.name = name
        self.host = host
        self.client = httpx.AsyncClient(
            base_url=settings.manager.url,
            transport=transport,
            verify=client_tls(settings),
            headers={"x-tracer-internal": settings.internal_token.get_secret_value()},
        )

    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        body = {
            "provider": self.provider,
            "name": self.name,
            "system": system,
            "user": user,
            "answer_schema": schema,
            "max_output_tokens": max_output_tokens,
            "timeout_s": max(1.0, timeout_s),
        }
        try:
            response = await self.client.post("/complete", json=body, timeout=timeout_s + 5)
        except httpx.TimeoutException as error:
            raise ModelTimeout(f"no answer within {timeout_s:.0f} s") from error
        except httpx.HTTPError as error:
            raise ModelUnavailable("The model service is not reachable.") from error
        if response.status_code == 504:
            raise ModelTimeout(f"no answer within {timeout_s:.0f} s")
        if response.status_code >= 400:
            raise ModelUnavailable(
                str(response.json().get("detail", "The model service refused the request."))
            )
        return ModelResult(**response.json())

    async def info(self) -> ModelInfo:
        return ModelInfo(self.name, f"online:{self.provider}", None, {}, external=self.host)
