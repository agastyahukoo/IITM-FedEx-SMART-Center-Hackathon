from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from tracer.domain.base import Grade, Severity, TracerModel, Verdict
from tracer.domain.challenge import Challenge
from tracer.domain.evidence import Derivation, Evidence
from tracer.domain.graph import Edge
from tracer.domain.reasoning import Claim, Guard, Hypothesis, Recommendation


class NarrativeLine(TracerModel):
    text: str
    cites: list[str] = Field(default_factory=list)

    source: Literal["model", "rules"] = "rules"
    wording: Literal["claims", "model"] = "claims"


class Suggestion(TracerModel):
    key: str
    check: str
    capability: str
    resource: str
    revision: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    source: Literal["order", "mechanism"] = "order"
    rule_rank: int | None = None
    outcome: Literal["cited", "returned", "executed", "already_read", "skipped"] = "skipped"
    reason: str = ""
    evidence_ids: list[str] = Field(default_factory=list)


class Attempt(TracerModel):
    number: int
    purpose: Literal[
        "order_checks",
        "separate_rivals",
        "add_claims",
        "word_advice",
        "weakest_premise",
        "order_summary",
        "suggest_leads",
    ]
    status: Literal["used", "rejected", "unavailable", "timed_out", "disabled", "skipped"]
    trigger: str | None = None
    trigger_evidence: list[str] = Field(default_factory=list)
    default_choice: str | None = None
    model_choice: str | None = None
    rule_rank: int | None = None
    rival: str | None = None
    cited_evidence: list[str] = Field(default_factory=list)
    disproved_by: str | None = None
    returned_evidence: list[str] = Field(default_factory=list)
    verdict: str | None = None
    consequence: str = "none"
    rejected: list[str] = Field(default_factory=list)
    fallback_reason: str | None = None
    latency_s: float | None = None
    calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    prompt_version: str | None = None
    prompt_sha256: str | None = None
    model_digest: str | None = None


class RoleDecision(TracerModel):
    checks: list[str] = Field(default_factory=list)
    result_ids: list[str] = Field(default_factory=list)
    accepted: list[str] = Field(default_factory=list)
    rejected: list[dict[str, str]] = Field(default_factory=list)
    reason: str | None = None
    effect: str = "none"
    selected_check: str | None = None
    selected_evidence: list[str] = Field(default_factory=list)
    cited_by: list[str] = Field(default_factory=list)
    influence: Literal["none", "executed", "cited"] = "none"
    suggestions: list[Suggestion] = Field(default_factory=list)
    attempts: list[Attempt] = Field(default_factory=list)


class AiRole(TracerModel):
    role: Literal["planner", "diagnostician", "adviser", "narrator", "lead"]
    status: Literal["used", "rejected", "unavailable", "timed_out", "disabled", "skipped", "off"]
    summary: str
    accepted: int = 0
    rejected: int = 0
    details: dict[str, Any] = Field(default_factory=dict)
    decision: RoleDecision = Field(default_factory=lambda: RoleDecision())


class AiContribution(TracerModel):
    model_enabled: bool = False
    model_name: str = "disabled"
    statement: str = (
        "The model did not take part in this run; every result comes from rules over the evidence."
    )
    roles: list[AiRole] = Field(default_factory=list)


class ConnectedSource(TracerModel):
    name: str
    provider: str
    outcome: str
    observed_at: datetime
    records: int = 0
    requests: int = 0
    retries: int = 0
    newest_record_at: datetime | None = None
    stale: bool = False


class InputSource(TracerModel):
    mode: Literal["recorded_bundle", "live_collection", "none"] = "recorded_bundle"
    snapshot: str | None = None
    collected_at: datetime | None = None
    files: int = 0
    digest: str | None = None
    sources: list[ConnectedSource] = Field(default_factory=list)


class Identity(TracerModel):
    incident_id: str
    run_id: str
    revision: int
    parent_revision: int | None = None
    environment: str
    input_fingerprint: str
    data_cutoff: datetime
    created_at: datetime
    status: str = "awaiting_review"
    degraded: bool = False
    degraded_reasons: list[str] = Field(default_factory=list)
    reasoning: Literal["rules_only", "model"] = "rules_only"
    follow_up_question: str | None = None
    milestone: int = 2
    what_changed: dict[str, list[str]] | None = None
    follow_up_answer: str | None = None
    follow_up_basis: str | None = None
    input_source: InputSource = Field(default_factory=lambda: InputSource())


class Statement(TracerModel):
    text: str
    evidence_ids: list[str] = Field(default_factory=list)


class GroupedAlert(TracerModel):
    signal_id: str
    source_event_id: str
    rule: str
    fired_at: datetime
    grouping_reason: str
    evidence_ids: list[str] = Field(default_factory=list)


class Locations(TracerModel):
    alerting_asset: str | None = None
    first_failing_component: str | None = None
    first_failing_time: datetime | None = None
    suspected_initiating_change: str | None = None
    initiating_change_time: datetime | None = None
    ordering_note: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class SeverityFactor(TracerModel):
    name: str
    finding: str
    raises: bool = False
    recorded: bool = True
    evidence_ids: list[str] = Field(default_factory=list)


class SeverityResult(TracerModel):
    level: Severity
    rule: str
    provisional: bool = False
    factors: list[SeverityFactor] = Field(default_factory=list)
    elements: list[dict[str, Any]] = Field(default_factory=list)
    missing_policy_data: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    basis: dict[str, Any] = Field(default_factory=dict)


class Observation(TracerModel):
    trigger: str
    trigger_evidence_ids: list[str]
    alerts: list[GroupedAlert]
    other_alerts: list[GroupedAlert] = Field(default_factory=list)
    separate_issues: list[Statement] = Field(default_factory=list)
    verdict: Verdict
    verdict_reason: str
    recovery_status: str
    failure_class_provisional: str | None = None
    failure_class_final: str | None = None
    locations: Locations
    policy: dict[str, Any] = Field(default_factory=dict)
    lateness: dict[str, Any] = Field(default_factory=dict)
    severity: SeverityResult


class TimelineEntry(TracerModel):
    time: datetime
    label: str
    kind: str
    evidence_ids: list[str]
    after_first_failure: bool = False


class LoopEntry(TracerModel):
    return_number: int
    unresolved_question: str
    read_requested: str
    result: str
    stop_reason: str | None = None


class ImpactItem(TracerModel):
    asset: str
    asset_type: str
    status: Literal["confirmed_affected", "at_risk", "healthy"]
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)
    criticality: str = "unknown"


class Dependency(TracerModel):
    component: str
    component_type: str
    distance: int
    condition: str
    evidence_ids: list[str] = Field(default_factory=list)


class PropagationStep(TracerModel):
    order: int
    component: str
    what: str
    time: datetime | None = None
    evidence_ids: list[str] = Field(default_factory=list)


class Dependencies(TracerModel):
    centre: str | None = None
    upstream: list[Dependency] = Field(default_factory=list)
    downstream: list[Dependency] = Field(default_factory=list)
    propagation: list[PropagationStep] = Field(default_factory=list)
    note: str = ""


class Knowledge(TracerModel):
    confirmed: list[Statement] = Field(default_factory=list)
    inferred: list[Statement] = Field(default_factory=list)
    assumed: list[str] = Field(default_factory=list)
    evidence_available: dict[str, int] = Field(default_factory=dict)
    evidence_unavailable: list[str] = Field(default_factory=list)


class Investigation(TracerModel):
    timeline: list[TimelineEntry]
    last_good_run: dict[str, Any] | None = None
    first_bad_run: dict[str, Any] | None = None
    observed_differences: list[dict[str, Any]] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    handles: dict[str, str] = Field(default_factory=dict)
    dependencies: Dependencies = Field(default_factory=lambda: Dependencies())
    impact: list[ImpactItem] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    loops: list[LoopEntry] = Field(default_factory=list)
    stop_reason: str | None = None
    coverage_gaps: list[str] = Field(default_factory=list)
    coverage_notes: list[str] = Field(default_factory=list)
    skipped_checks: list[str] = Field(default_factory=list)
    history_hints: list[dict[str, Any]] = Field(default_factory=list)


class CausalLink(TracerModel):
    order: int
    claim_id: str
    statement: str
    status: str
    supporting_ids: list[str]
    counterevidence_ids: list[str] = Field(default_factory=list)
    reversing_evidence: str = ""


class Lead(TracerModel):
    """Something the model thinks is worth checking. No rule confirmed it."""

    explanation: str
    reason: str
    check: str
    evidence_ids: list[str]


class Diagnosis(TracerModel):
    symptom: str
    initiating_event: str | None = None
    root_cause: str | None = None
    root_cause_statement: str
    failure_class: str
    causal_links: list[CausalLink]
    claims: list[Claim]
    cause_grade: Grade
    grade_reasons: list[str]
    counterevidence: list[str] = Field(default_factory=list)
    missing_checks: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    rival: dict[str, Any] | None = None
    leading_mechanism: str | None = None
    leading_standing: Literal["established", "supported", "suspected", "weak", "none"] = "none"
    narrative: list[NarrativeLine] = Field(default_factory=list)
    leads: list[Lead] = Field(default_factory=list)


class EvidenceSection(TracerModel):
    records: list[Evidence]
    derivations: list[Derivation]


class DecisionSubject(TracerModel):
    kind: Literal["recommendation", "assessment"]
    text: str
    approve_label: str
    revision: int
    fingerprint: str


class BriefPoint(TracerModel):
    text: str
    evidence_ids: list[str] = Field(default_factory=list)


class DecisiveRecord(TracerModel):
    evidence_id: str
    text: str
    why: str


class DecisionBrief(TracerModel):
    component: str
    consequence: BriefPoint
    cause: str
    response: str
    proposed: bool
    cause_confidence: str
    advice_confidence: str | None = None
    objection: BriefPoint
    blocker: BriefPoint | None = None
    decisive: DecisiveRecord | None = None


class ReviewSection(TracerModel):
    review_required: Literal[True] = True
    subject: DecisionSubject | None = None
    outcome: str = "Awaiting review"
    brief: DecisionBrief | None = None
    resolution: str | None = None
    reviewed_fingerprint: str | None = None
    decision_state: str = "awaiting_review"
    reviewer_reference: str | None = None
    decided_at: datetime | None = None
    reason: str | None = None
    question: str | None = None
    follow_up_run_id: str | None = None


class RunDeclaration(TracerModel):
    model_name: str
    model_digest: str
    ollama_version: str | None = None
    prompt_hashes: dict[str, str]
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    playbook_versions: dict[str, str]
    seed: int
    sampling: dict[str, Any]
    tokens: dict[str, int]
    token_counts: Literal["reported", "partly_estimated", "none"] = "none"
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
    coverage_gaps: list[str]
    external_services: list[str]
    cost_basis: str
    trace_reference: str


class ApprovalPackage(TracerModel):
    identity: Identity
    observation: Observation
    investigation: Investigation
    diagnosis: Diagnosis
    knowledge: Knowledge = Field(default_factory=lambda: Knowledge())
    evidence: EvidenceSection
    recommendation: Recommendation
    challenge: Challenge | None = None
    prevention: Guard | None = None
    review: ReviewSection = Field(default_factory=ReviewSection)
    ai_contribution: AiContribution = Field(default_factory=AiContribution)
    run_declaration: RunDeclaration
    fingerprint: str = ""
