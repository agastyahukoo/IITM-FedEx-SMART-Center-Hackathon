from typing import Literal

from pydantic import Field

from tracer.domain.base import Grade, TracerModel
from tracer.domain.reasoning import PremiseResult

CHALLENGE_VERSION: Literal["1.0"] = "1.0"


class PremiseChange(TracerModel):
    premise_id: str
    question: str
    before: PremiseResult
    after: PremiseResult
    finding: str
    needed: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class ExcludedSource(TracerModel):
    """One source with every copy of it, and the derived values that needed it."""

    label: str
    origins: list[str]
    evidence_ids: list[str]
    derivation_ids: list[str] = Field(default_factory=list)


class Scenario(TracerModel):
    scenario_id: str
    role: Literal["change_proof", "diagnosis_proof", "control"]
    excluded: ExcludedSource
    diagnosis: Literal["cause_supported", "cause_needs_evidence", "outside_scope"]
    cause_grade: Grade
    proposal: Literal["still_supported", "withheld", "cannot_assess"]
    changed_premises: list[PremiseChange] = Field(default_factory=list)
    remaining_ids: list[str] = Field(default_factory=list)
    lost_statements: list[str] = Field(default_factory=list)
    kept_statements: list[str] = Field(default_factory=list)
    request: str | None = None
    explanation: str
    reason_codes: list[str] = Field(default_factory=list)


class Challenge(TracerModel):
    """How the published change depends on its sources. It never replaces the published decision."""

    version: Literal["1.0"] = CHALLENGE_VERSION
    status: Literal["available", "unavailable"]
    reason: str | None = None
    policy_version: str | None = None
    component: str | None = None
    mechanism: str | None = None
    change: str | None = None
    cause_grade: Grade | None = None
    premises_checked: int = 0
    scenarios: list[Scenario] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    runtime_ms: float = 0
    source_reads: int = 0
    model_calls: int = 0
