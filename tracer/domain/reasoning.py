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
    relation: Literal["none", "refined", "competes", "independent"] = "none"
    related_to: str | None = None
    separating_check: str | None = None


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


class Operation(StrEnum):
    rename_field = "rename_field"
    cast_field = "cast_field"
    guard_division = "guard_division"
    qualify_name = "qualify_name"
    leave_out_field = "leave_out_field"
    restore_lines = "restore_lines"
    restore_setting = "restore_setting"
    restore_binding = "restore_binding"
    restore_version = "restore_version"


class ProposedChange(TracerModel):
    """The change itself, for a person to review and apply. Tracer has no way to apply it."""

    kind: ChangeKind
    operation: Operation | None = None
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


class ExposedAsset(TracerModel):
    name: str
    asset_type: str
    criticality: str = "unknown"
    distance: int = 0
    state: Literal["hurt", "at_risk", "healthy", "unknown"]
    effect: str
    evidence_ids: list[str] = Field(default_factory=list)


class ChangeExposure(TracerModel):
    """Who the proposed change would reach, hurt by the incident or not."""

    target: str
    starts_at: list[str]
    assets: list[ExposedAsset]
    reached: int
    truncated: bool = False
    unknown: list[str] = Field(default_factory=list)


class AcceptanceCheck(TracerModel):
    """One thing to look at before or after acting, with the value or range that the records support."""

    stage: Literal["before", "after"]
    question: str
    expected: str
    known: bool = True
    if_not: str
    evidence_ids: list[str] = Field(default_factory=list)


class PremiseResult(StrEnum):
    supported = "supported"
    contradicted = "contradicted"
    unknown = "unknown"
    inapplicable = "inapplicable"


class PremiseStage(StrEnum):
    """Whether the records must settle a premise before advice is given, or a person before it is carried out."""

    before_proposing = "before_proposing"
    before_applying = "before_applying"


class Premise(TracerModel):
    premise_id: str
    question: str
    result: PremiseResult
    stage: PremiseStage = PremiseStage.before_proposing
    finding: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    conflicting_ids: list[str] = Field(default_factory=list)
    needed: str | None = None

    @property
    def blocks(self) -> bool:
        if self.result is PremiseResult.contradicted:
            return True
        return self.stage is PremiseStage.before_proposing and self.result is PremiseResult.unknown


class ChangeScope(TracerModel):
    kind: ChangeKind
    repository: str | None = None
    file: str | None = None
    revision: str | None = None
    lines: list[int] = Field(default_factory=list)
    resource: str | None = None
    setting: str | None = None


class RehearsalStep(TracerModel):
    """One query on one set of made-up tables."""

    step: Literal["before", "now", "changed"]
    title: str
    ran: bool
    outcome: str
    columns: list[str] = Field(default_factory=list)
    rows: int | None = None


class Rehearsal(TracerModel):
    """What the failing query and the changed one do on made-up rows, in tables built from the recorded columns."""

    status: Literal["confirmed", "runs", "fails", "differs", "not_reproduced", "unavailable"]
    summary: str
    reproduced: bool = False
    recorded_error: str | None = None
    steps: list[RehearsalStep] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    engine: str | None = None
    runtime_ms: float = 0


class GuardReading(TracerModel):
    time: datetime
    label: str
    fires: bool
    evidence_ids: list[str] = Field(default_factory=list)


class Guard(TracerModel):
    """A check that would have caught the incident before anyone was alerted, replayed over the records."""

    kind: Literal["schema", "metric", "quota", "access", "completeness", "trial", "query"]
    rule: str
    runs: str
    summary: str
    caught_at: datetime
    lead_minutes: float
    before: str
    quiet: int
    false_alarms: int = 0
    readings: list[GuardReading]
    limits: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class ProposalDecision(TracerModel):
    """Whether the evidence lets this advice be given, and the premises that decided it."""

    policy_version: str
    playbook: str
    outcome: Literal["proposed", "withheld"]
    premises: list[Premise] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    scope: ChangeScope | None = None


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
    rehearsal: Rehearsal | None = None
    exposure: ChangeExposure | None = None
    acceptance: list[AcceptanceCheck] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    advice_grade: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    phase_note: str | None = None
    withheld_reason: str | None = None
    decision: ProposalDecision | None = None
