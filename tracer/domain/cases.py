from datetime import datetime
from typing import Any

from pydantic import Field

from tracer.domain.base import IncidentStatus, RunStatus, Stage, TracerModel


class Incident(TracerModel):
    incident_id: str
    environment: str
    project_scope: str
    created_at: datetime
    status: IncidentStatus = IncidentStatus.queued
    current_revision: int | None = None


class ResourceRef(TracerModel):
    display_name: str
    resource_type: str
    native_identity: dict[str, Any] = Field(default_factory=dict)


class Signal(TracerModel):
    signal_id: str
    source: str
    source_event_id: str
    fired_at: datetime
    rule: str
    threshold: str | None = None
    reporting_interval: str | None = None
    resource_ref: ResourceRef
    payload_sanitised: dict[str, Any] = Field(default_factory=dict)


class BudgetState(TracerModel):
    source_attempts_used: int = 0
    model_calls_used: int = 0
    model_calls_completed: int = 0
    model_calls_failed: int = 0
    input_tokens_used: int = 0
    output_tokens_used: int = 0
    token_counts_estimated: int = 0
    returns_used: int = 0
    cache_hits: int = 0
    retries: int = 0
    denials: int = 0


class Run(TracerModel):
    run_id: str
    incident_id: str
    parent_run_id: str | None = None
    follow_up_question: str | None = None
    data_cutoff: datetime
    deadline: datetime
    stage: Stage | None = None
    status: RunStatus = RunStatus.queued
    budget_state: BudgetState = Field(default_factory=BudgetState)
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    next_seq: int = 1
    last_complete_stage: Stage | None = None
    scope: dict[str, Any] = Field(default_factory=dict)


class ResourceHandle(TracerModel):
    handle: str
    incident_id: str
    resource_type: str
    display_name: str
    native_identity: dict[str, Any] = Field(default_factory=dict, exclude=True)
    discovered_in: str | None = None


class HandleView(TracerModel):
    handle: str
    resource_type: str
    display_name: str
    discovered_in: str | None = None
