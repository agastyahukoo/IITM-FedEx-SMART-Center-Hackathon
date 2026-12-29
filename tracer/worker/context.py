import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from tracer.common.canonical import canonical_json
from tracer.common.ids import new_attempt_id
from tracer.common.settings import Settings
from tracer.domain.base import SourceOutcome
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Derivation, Evidence, GatewayRequest, GatewayResponse, TimeWindow
from tracer.gateway.catalog import CAPABILITIES
from tracer.worker.book import EvidenceBook
from tracer.worker.budget import BudgetManager
from tracer.worker.gateway_client import GatewayClient
from tracer.worker.trace import TraceWriter


@dataclass
class ReadResult:
    response: GatewayResponse | None
    handle: HandleView
    capability: str
    skipped_reason: str | None = None

    @property
    def records(self) -> list[Any]:
        return self.response.records if self.response else []

    @property
    def outcome(self) -> SourceOutcome | None:
        return self.response.source_status.outcome if self.response else None


@dataclass
class RunContext:
    settings: Settings
    engine: Engine
    gateway: GatewayClient
    budget: BudgetManager
    trace: TraceWriter
    book: EvidenceBook
    incident_id: str
    run_id: str
    data_cutoff: datetime
    source_outcomes: list[dict[str, Any]] = field(default_factory=list)

    async def read(
        self,
        capability: str,
        handle: HandleView,
        *,
        question: str,
        reason: str | None = None,
        window: TimeWindow | None = None,
        known_revision: str | None = None,
        parameters: dict[str, Any] | None = None,
        limit: int | None = None,
        hypothesis_id: str | None = None,
    ) -> ReadResult:
        if not self.budget.can_read():
            self.trace.emit(
                "budget_limit",
                capability=capability,
                question=question,
                detail={"limit": self.budget.limits_hit[-1]},
            )
            return ReadResult(None, handle, capability, self.budget.limits_hit[-1])
        self.trace.emit(
            "check_selected",
            capability=capability,
            question=question,
            hypothesis_id=hypothesis_id,
            next_step_reason=reason,
            parameters={"resource": handle.display_name, **(parameters or {})},
        )
        collected: list[Any] = []
        response: GatewayResponse | None = None
        token: str | None = None
        while True:
            request = self.request_for(
                capability, handle, window, known_revision, parameters, limit, token=token
            )
            response = await self.gateway.read(request)
            denied = response.source_status.outcome is SourceOutcome.denied
            self.budget.record_read(capability, response.cost.attempts, response.cost.cache_hit, denied)
            self.book.note_exclusions(capability, response.coverage_notes)
            for record in response.records:
                self.report_flags(record)
                self.book.add(record)
            for view in response.new_handles:
                self.book.add_handle(view)
            collected.extend(response.records)
            if not (response.next_page_token and response.truncated and self.budget.can_read()):
                break
            token = response.next_page_token
        assert response is not None
        response.records = collected
        outcome = response.source_status.outcome
        self.source_outcomes.append(
            {
                "capability": capability,
                "resource": handle.display_name,
                "outcome": outcome.value,
                "note": response.source_status.coverage_note,
            }
        )
        if outcome is SourceOutcome.denied:
            self.trace.emit(
                "read_denied",
                capability=capability,
                outcome="denied",
                detail={"reason": response.denial_reason},
            )
        else:
            self.trace.emit(
                "read_completed",
                capability=capability,
                outcome=outcome.value,
                duration_ms=response.cost.duration_ms,
                evidence_ids=self.book.ids(collected),
                parameters={"resource": handle.display_name, "cache_hit": response.cost.cache_hit},
                detail={
                    "scope_exclusions": [
                        n for n in response.coverage_notes if n.startswith("scope excluded ")
                    ]
                },
            )
        return ReadResult(response, handle, capability)

    def request_for(
        self,
        capability: str,
        handle: HandleView,
        window: TimeWindow | None = None,
        known_revision: str | None = None,
        parameters: dict[str, Any] | None = None,
        limit: int | None = None,
        token: str | None = None,
    ) -> GatewayRequest:
        return GatewayRequest(
            incident_id=self.incident_id,
            run_id=self.run_id,
            attempt_id=new_attempt_id(),
            capability=capability,
            resource_handle=handle.handle,
            time_window=window,
            known_revision=known_revision,
            page_token=token,
            limit=limit or min(CAPABILITIES[capability].limit_cap, 40),
            parameters=parameters or {},
        )

    def report_flags(self, record: Evidence) -> None:
        found = [f for f in record.flags if f.get("kind") == "possible_injection"]
        if not found or record.evidence_id in self.book.items:
            return
        self.trace.emit(
            "suspicious_text",
            capability=record.capability,
            evidence_ids=[record.evidence_id],
            outcome="isolated",
            detail={
                "fields": sorted({str(f.get("field")) for f in found}),
                "reasons": sorted({str(r) for f in found for r in f.get("reasons") or []}),
                "handling": "kept as quoted evidence, never read as an instruction and never sent to the model",
            },
        )

    async def read_many(self, requests: list[dict[str, Any]]) -> list[ReadResult]:
        ordered = sorted(requests, key=lambda r: (r["capability"], r["handle"].display_name))
        if len(ordered) > 1 and self.settings.budget.in_flight > 1 and self.budget.can_read():
            await self.gateway.prepare(
                [
                    self.request_for(
                        asked["capability"],
                        asked["handle"],
                        asked.get("window"),
                        asked.get("known_revision"),
                        asked.get("parameters"),
                        asked.get("limit"),
                    )
                    for asked in ordered
                ]
            )
        return [await self.read(**request) for request in ordered]

    def derive(
        self, kind: str, inputs: list[str], method: str, parameters: dict[str, Any], result: dict[str, Any]
    ) -> Derivation:
        key_inputs = sorted(inputs)
        payload = {"kind": kind, "inputs": key_inputs, "parameters": json.loads(canonical_json(parameters))}
        for existing in self.book.derivations.values():
            if (
                existing.kind == kind
                and sorted(existing.inputs) == key_inputs
                and existing.parameters == payload["parameters"]
            ):
                return existing
        with self.engine.begin() as connection:
            connection.execute(
                text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"derivation:{self.incident_id}"}
            )
            content = {
                "i": self.incident_id,
                "k": kind,
                "inp": json.dumps(key_inputs),
                "m": method,
                "p": json.dumps(payload["parameters"]),
                "res": canonical_json(result).decode(),
            }

            known = connection.execute(
                text(
                    "select min(derivation_id) from derivations where incident_id = :i and kind = :k and method = :m"
                    " and inputs = cast(:inp as jsonb) and parameters = cast(:p as jsonb)"
                    " and result = cast(:res as jsonb)"
                ),
                content,
            ).scalar_one()
            number = connection.execute(
                text("select count(distinct derivation_id) + 1 from derivations where incident_id = :i"),
                content,
            ).scalar_one()
            derivation = Derivation(
                derivation_id=known or f"D{number}",
                incident_id=self.incident_id,
                kind=kind,
                inputs=key_inputs,
                method=method,
                parameters=payload["parameters"],
                result=json.loads(content["res"]),
            )
            connection.execute(
                text(
                    "insert into derivations (incident_id, derivation_id, run_id, kind, inputs, method, parameters, result)"
                    " values (:i, :d, :r, :k, cast(:inp as jsonb), :m, cast(:p as jsonb), cast(:res as jsonb))"
                ),
                {**content, "d": derivation.derivation_id, "r": self.run_id},
            )
        self.book.derivations[derivation.derivation_id] = derivation
        return derivation
