from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field

from tracer.domain.base import TracerModel


class HypothesisStatus(StrEnum):
    open = "open"
    supported = "supported"
    weakened = "weakened"
    rejected = "rejected"
    unresolved = "unresolved"


class Hypothesis(TracerModel):
    hypothesis_id: str
    failure_class: str
    component: str | None = None
    mechanism: str
    description: str = ""
    expected_observations: list[str] = Field(default_factory=list)
    contradicting_observations: list[str] = Field(default_factory=list)
    corroborating_observations: list[str] = Field(default_factory=list)
    trigger_observations: list[str] = Field(default_factory=list)
    cheapest_discriminating_check: str | None = None
    status: HypothesisStatus = HypothesisStatus.open
    closure_reason: str | None = None
    evidence_for: list[str] = Field(default_factory=list)
    evidence_against: list[str] = Field(default_factory=list)
    source: str = "generic"
    defining_observed: bool = False


class ClaimKind(StrEnum):
    observed = "observed"
    inferred = "inferred"
    computed = "computed"


class ClaimStatus(StrEnum):
    established = "established"
    inferred = "inferred"
    rejected = "rejected"


class TimeInterval(TracerModel):
    start: datetime | None = None
    end: datetime | None = None


class Claim(TracerModel):
    claim_id: str
    subject: str | None = None
    relation: str
    object: str
    kind: ClaimKind
    time_interval: TimeInterval | None = None
    supporting_ids: list[str] = Field(default_factory=list)
    conflicting_ids: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    quoted: list[str] = Field(default_factory=list)
    values: list[str] = Field(default_factory=list)
    mechanism_fact: str | None = None
    revision: str | None = None
    cause_time: datetime | None = None
    effect_time: datetime | None = None
    on_chain: bool = False
    origin: str = "deterministic"
    validator_results: dict[str, str] = Field(default_factory=dict)
    status: ClaimStatus = ClaimStatus.inferred
    statement: str = ""


class ResponseType(StrEnum):
    code_change = "code_change"
    config_change = "config_change"
    permission_review = "permission_review"
    infrastructure_correction = "infrastructure_correction"
    data_reconciliation = "data_reconciliation"
    wait_and_recheck = "wait_and_recheck"
    escalation = "escalation"
    collect_evidence = "collect_evidence"
    monitor_review = "monitor_review"


class RecommendationStatus(StrEnum):
    proposed_not_applied = "proposed_not_applied"
    withheld_pending_evidence = "withheld_pending_evidence"
    none = "none"


class ChangeKind(StrEnum):
    code_patch = "code_patch"
    config_setting = "config_setting"
    access_binding = "access_binding"
    dependency_version = "dependency_version"


class ProposedChange(TracerModel):
    """The change itself, for a person to review and apply. Tracer has no way to apply it."""

    kind: ChangeKind
    label: Literal["PROPOSED, NOT APPLIED"] = "PROPOSED, NOT APPLIED"
    repository: str | None = None
    file: str | None = None
    revision: str | None = None
    line: int | None = None
    resource: str | None = None
    setting: str | None = None
    diff: str
    basis: str
    evidence_ids: list[str] = Field(default_factory=list)


class AffectedComponent(TracerModel):
    name: str
    effect: str
    evidence_ids: list[str] = Field(default_factory=list)


class Recommendation(TracerModel):
    response_type: ResponseType | None = None
    scope: str = ""
    target: dict[str, str | int] | str = "unknown"
    description: str = ""
    before_after: str | None = None
    proposed_change: ProposedChange | None = None
    status: RecommendationStatus = RecommendationStatus.none
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    validation: list[str] = Field(default_factory=list)
    rollback: str = ""
    owner: str | None = None
    prerequisites: list[str] = Field(default_factory=list)
    affected_components: list[AffectedComponent] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    advice_grade: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    phase_note: str | None = None
    withheld_reason: str | None = None
