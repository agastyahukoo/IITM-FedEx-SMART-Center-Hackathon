from datetime import datetime
from typing import Any

from pydantic import Field

from tracer.domain.base import TracerModel, Verdict
from tracer.domain.cases import HandleView
from tracer.domain.package import AiRole, ImpactItem, LoopEntry, TimelineEntry
from tracer.domain.reasoning import Claim, Guard, Hypothesis, HypothesisStatus, Recommendation


class WorkflowState(TracerModel):
    incident_id: str
    run_id: str
    data_cutoff: datetime
    deadline: datetime
    environment: str = "unknown"
    project: str = "unknown"
    input_source: dict[str, Any] = Field(default_factory=dict)
    primary_alert_id: str | None = None
    handles: list[HandleView] = Field(default_factory=list)
    alert_stream: str | None = None
    verdict: Verdict | None = None
    verdict_reason: str = ""
    recovery_status: str = "not_applicable"
    signal_kind: str | None = None
    signal_verified: bool = True
    disputes: list[dict[str, Any]] = Field(default_factory=list)
    separate_issues: list[dict[str, Any]] = Field(default_factory=list)
    alerts: list[dict[str, Any]] = Field(default_factory=list)
    lateness: dict[str, Any] = Field(default_factory=dict)
    policy: dict[str, Any] = Field(default_factory=dict)
    alerting_asset: str | None = None
    alerting_criticality: str = "unknown"
    stated_severity: str | None = None
    target_batch: datetime | None = None
    locations: dict[str, Any] = Field(default_factory=dict)
    failure_class_provisional: str | None = None
    failure_class_final: str | None = None
    edges: list[dict[str, Any]] = Field(default_factory=list)
    healthy_nodes: list[str] = Field(default_factory=list)
    traversal_gaps: list[str] = Field(default_factory=list)
    comparison: dict[str, Any] = Field(default_factory=dict)
    timeline: list[TimelineEntry] = Field(default_factory=list)
    observed_differences: list[dict[str, Any]] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    active_playbooks: list[str] = Field(default_factory=list)
    checks_done: list[str] = Field(default_factory=list)
    pending_checks: list[dict[str, Any]] = Field(default_factory=list)
    skipped_checks: list[str] = Field(default_factory=list)
    coverage_gaps: list[str] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    returns_used: int = 0
    loops: list[LoopEntry] = Field(default_factory=list)
    stop_reason: str | None = None
    impact: list[ImpactItem] = Field(default_factory=list)
    severity: dict[str, Any] = Field(default_factory=dict)
    cause: dict[str, Any] = Field(default_factory=dict)
    history_hints: list[dict[str, Any]] = Field(default_factory=list)
    recommendation: Recommendation | None = None
    prevention: Guard | None = None
    degraded: bool = False
    ai_roles: list[AiRole] = Field(default_factory=list)
    degraded_reasons: list[str] = Field(default_factory=list)
    next_stage: str = "observe"
    facts: dict[str, Any] = Field(default_factory=dict)
    roles: dict[str, str] = Field(default_factory=dict)
    follow_up_question: str | None = None
    follow_up_context: dict[str, Any] = Field(default_factory=dict)
    model_check: dict[str, Any] | None = None
    model_checks: list[dict[str, Any]] = Field(default_factory=list)
    explanation: dict[str, Any] | None = None
    second_choice: dict[str, Any] | None = None

    def mark_degraded(self, reason: str) -> None:
        self.degraded = True
        if reason not in self.degraded_reasons:
            self.degraded_reasons.append(reason)

    def rules_know(self) -> bool:
        """Whether the rules already hold a supported explanation."""
        return any(h.status is HypothesisStatus.supported for h in self.hypotheses)

    def diagnosable(self) -> bool:
        if self.verdict is None:
            return False
        located = self.locations.get("first_failing_component") is not None
        return self.verdict.needs_diagnosis or (self.verdict is Verdict.inconclusive and located)

    def gap(self, note: str) -> None:
        if note not in self.coverage_gaps:
            self.coverage_gaps.append(note)
