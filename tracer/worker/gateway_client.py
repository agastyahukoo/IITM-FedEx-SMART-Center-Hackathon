import asyncio
import contextlib
import time
from typing import Any, Protocol

import httpx

from tracer.common.settings import Settings
from tracer.common.transport import client_tls
from tracer.db.access import scope
from tracer.domain.base import SourceOutcome
from tracer.domain.evidence import GatewayRequest, GatewayResponse, ReadCost, SourceStatus
from tracer.gateway.models import OpenResponse

RETRY_S = 1.0
TRY_AGAIN = {502, 503, 504}


def lease_headers() -> dict[str, str]:
    bound = scope.get()
    return {"X-Tracer-Lease": bound[2]} if bound else {}


class GatewayClient(Protocol):
    async def open(self, run_id: str) -> OpenResponse: ...

    async def read(self, request: GatewayRequest) -> GatewayResponse: ...

    async def prepare(self, requests: list[GatewayRequest]) -> None: ...


class GatewayRefused(Exception):
    pass


class HttpGatewayClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.wait_s = settings.gateway.startup_wait_s
        self.reconnect_s = settings.gateway.reconnect_s
        self.open_s = settings.budget.request_timeout_s * 2 + 5
        if settings.connectors.registry is not None:
            self.open_s += settings.connectors.deadline_s
        self.client = httpx.AsyncClient(
            base_url=settings.gateway.url,
            headers={"Authorization": f"Bearer {settings.gateway_token.get_secret_value()}"},
            timeout=settings.budget.request_timeout_s * 2 + 5,
            transport=transport,
            verify=client_tls(settings),
        )

    async def open(self, run_id: str) -> OpenResponse:
        limit = time.monotonic() + self.wait_s
        while True:
            try:
                response = await self.client.post(
                    f"/v1/runs/{run_id}/open", headers=lease_headers(), timeout=self.open_s
                )
                if response.status_code in TRY_AGAIN:
                    raise httpx.ConnectError("the evidence gateway is not available")
                response.raise_for_status()
                break
            except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:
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
            response = await self.ask("/v1/read", payload)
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

    async def ask(self, path: str, payload: dict[str, Any]) -> httpx.Response:
        limit = time.monotonic() + self.reconnect_s
        while True:
            try:
                response = await self.client.post(path, json=payload, headers=lease_headers())
                if response.status_code not in TRY_AGAIN:
                    return response.raise_for_status()
                failure: httpx.HTTPError = httpx.HTTPStatusError(
                    "the evidence gateway is not available", request=response.request, response=response
                )
            except httpx.TimeoutException:
                raise
            except httpx.TransportError as error:
                failure = error
            if time.monotonic() + RETRY_S > limit:
                raise failure
            await asyncio.sleep(RETRY_S)

    async def prepare(self, requests: list[GatewayRequest]) -> None:
        payload = {"reads": [request.model_dump(mode="json") for request in requests]}
        with contextlib.suppress(httpx.HTTPError):
            await self.client.post("/v1/prepare", json=payload, headers=lease_headers())

    async def close(self) -> None:
        await self.client.aclose()
