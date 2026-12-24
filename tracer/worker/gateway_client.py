import asyncio
import time
from typing import Any, Protocol

import httpx

from tracer.common.settings import Settings
from tracer.domain.base import SourceOutcome
from tracer.domain.evidence import GatewayRequest, GatewayResponse, ReadCost, SourceStatus
from tracer.gateway.models import OpenResponse

RETRY_S = 1.0


class GatewayClient(Protocol):
    async def open(self, run_id: str) -> OpenResponse: ...

    async def read(self, request: GatewayRequest) -> GatewayResponse: ...


class GatewayRefused(Exception):
    pass


class HttpGatewayClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.wait_s = settings.gateway.startup_wait_s
        self.client = httpx.AsyncClient(
            base_url=settings.gateway.url,
            headers={"Authorization": f"Bearer {settings.gateway_token.get_secret_value()}"},
            timeout=settings.budget.request_timeout_s * 2 + 5,
            transport=transport,
        )

    async def open(self, run_id: str) -> OpenResponse:
        limit = time.monotonic() + self.wait_s
        while True:
            try:
                response = await self.client.post(f"/v1/runs/{run_id}/open")
                response.raise_for_status()
                break
            except httpx.ConnectError as exc:
                if time.monotonic() + RETRY_S > limit:
                    raise GatewayRefused("the evidence gateway could not be reached") from exc
                await asyncio.sleep(RETRY_S)
            except httpx.HTTPStatusError as exc:
                raise GatewayRefused("the evidence gateway refused to open this run") from exc
            except httpx.HTTPError as exc:
                raise GatewayRefused("the evidence gateway did not answer") from exc
        return OpenResponse.model_validate(response.json())

    async def read(self, request: GatewayRequest) -> GatewayResponse:
        payload: dict[str, Any] = request.model_dump(mode="json")
        try:
            response = await self.client.post("/v1/read", json=payload)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            outcome = SourceOutcome.unavailable
            if isinstance(exc, httpx.TimeoutException):
                outcome = SourceOutcome.timeout
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403):
                outcome = SourceOutcome.denied
            return GatewayResponse(
                source_status=SourceStatus(
                    capability=request.capability,
                    outcome=outcome,
                    coverage_note="Evidence gateway did not supply this record.",
                ),
                cost=ReadCost(attempts=1),
            )
        return GatewayResponse.model_validate(response.json())

    async def close(self) -> None:
        await self.client.aclose()
