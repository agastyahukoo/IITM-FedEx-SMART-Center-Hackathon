from datetime import datetime
from typing import Any

from pydantic import Field

from tracer.domain.base import TracerModel


class TraceEvent(TracerModel):
    seq: int
    ts: datetime
    stage: str
    type: str
    question: str | None = None
    hypothesis_id: str | None = None
    status_change: str | None = None
    capability: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    duration_ms: int | None = None
    outcome: str | None = None
    tokens: dict[str, int] | None = None
    next_step_reason: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


TRACE_EVENT_TYPES = (
    "stage_started",
    "stage_completed",
    "check_selected",
    "source_collected",
    "read_completed",
    "read_denied",
    "suspicious_text",
    "hypothesis_opened",
    "hypothesis_updated",
    "model_call",
    "model_reconsidered",
    "claim_rejected",
    "claim_removed",
    "loop_return",
    "budget_limit",
    "change_rehearsed",
    "check_replayed",
    "challenge_assessed",
    "degraded",
    "conclusion",
    "package_published",
    "run_stopped",
)


class Usage(TracerModel):
    run_id: str
    model_name: str
    model_digest: str
    ollama_version: str | None = None
    input_tokens: int
    generated_tokens: int
    token_counts: str = "none"
    model_calls: int
    model_calls_completed: int = 0
    model_calls_failed: int = 0
    repairs: int
    source_calls: dict[str, int]
    cache_hits: int
    retries: int
    denials: int
    elapsed_s: float
    model_time_s: float
    resources: dict[str, Any] = Field(default_factory=dict)
    hardware_profile: dict[str, Any]
    external_services: list[str]
    cost_statement: str


class Manifest(TracerModel):
    incident_id: str
    revision: int
    input_fingerprint: str
    data_cutoff: datetime
    image_digests: dict[str, str]
    lockfile_hashes: dict[str, str]
    model_name: str
    model_digest: str
    inference_server_version: str | None
    seed: int
    sampling: dict[str, Any]
    prompt_hashes: dict[str, str]
    playbook_versions: dict[str, str]
    catalogue_version: str
    budgets: dict[str, Any]
    hardware_profile: dict[str, Any]
    git_revision: str
