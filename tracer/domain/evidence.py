from datetime import datetime
from typing import Any

from pydantic import Field

from tracer.domain.base import SourceOutcome, TracerModel
from tracer.domain.cases import HandleView


class Evidence(TracerModel):
    evidence_id: str
    incident_id: str
    capability: str
    source_type: str
    locator: dict[str, Any]
    origin_key: str
    origin_group: str | None = None
    event_time: datetime | None = None
    observation_time: datetime | None = None
    retrieval_time: datetime
    original_offset: str | None = None
    clock_uncertainty_ms: int | None = None
    revision: str | None = None
    units: dict[str, str] = Field(default_factory=dict)
    values: dict[str, Any] = Field(default_factory=dict)
    excerpt: str | None = None
    excerpt_omitted_reason: str | None = None
    sha256: str
    redactions: list[str] = Field(default_factory=list)
    flags: list[dict[str, Any]] = Field(default_factory=list)
    retrieved_by_attempt: str | None = None
    resource_handle: str | None = None
    run_id: str | None = None


class Derivation(TracerModel):
    derivation_id: str
    incident_id: str
    kind: str
    inputs: list[str]
    method: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)


class SourceStatus(TracerModel):
    capability: str
    outcome: SourceOutcome
    coverage_note: str | None = None


class TimeWindow(TracerModel):
    start: datetime
    end: datetime


class GatewayRequest(TracerModel):
    incident_id: str
    run_id: str
    attempt_id: str
    capability: str
    resource_handle: str
    time_window: TimeWindow | None = None
    known_revision: str | None = None
    page_token: str | None = None
    limit: int = 20
    parameters: dict[str, Any] = Field(default_factory=dict)


class ReadCost(TracerModel):
    duration_ms: int = 0
    attempts: int = 0
    bytes: int = 0
    cache_hit: bool = False


class GatewayResponse(TracerModel):
    source_status: SourceStatus
    coverage_notes: list[str] = Field(default_factory=list)
    records: list[Evidence] = Field(default_factory=list)
    new_handles: list[HandleView] = Field(default_factory=list)
    cost: ReadCost = Field(default_factory=ReadCost)
    truncated: bool = False
    redaction_count: int = 0
    injection_flags: list[str] = Field(default_factory=list)
    next_page_token: str | None = None
    denial_reason: str | None = None
