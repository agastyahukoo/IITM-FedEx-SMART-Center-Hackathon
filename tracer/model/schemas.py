from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedCheck(Strict):
    key: str | None = None
    capability: str
    resource: str


class PlannedHypothesis(Strict):
    mechanism_id: str | None = None
    description: str
    failure_class: str
    component: str | None = None
    expected_observations: list[str] = Field(default_factory=list)
    contradicting_observations: list[str] = Field(default_factory=list)
    check: ProposedCheck


class PlannerOutput(Strict):
    check_order: list[str] = Field(default_factory=list, max_length=8)
    hypotheses: list[PlannedHypothesis] = Field(default_factory=list, max_length=2)


class SecondDecision(Strict):
    rival: str = Field(max_length=12)
    cited_evidence: list[str] = Field(min_length=1, max_length=4)
    check: str = Field(max_length=12)
    disproved_by: str = Field(max_length=80)


class ModelClaim(Strict):
    subject: str | None = None
    relation: str
    object: str
    kind: Literal["observed", "inferred", "computed"]
    supporting_ids: list[str] = Field(default_factory=list)
    conflicting_ids: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    quoted: list[str] = Field(default_factory=list)


class DiagnosticianOutput(Strict):
    claims: list[ModelClaim] = Field(default_factory=list, max_length=6)
    open_questions: list[str] = Field(default_factory=list, max_length=3)
    proposed_grade: Literal["High", "Medium", "Low"]
    doubt: str | None = Field(default=None, max_length=240)
    doubt_evidence_ids: list[str] = Field(default_factory=list, max_length=4)


class SuggestedLead(Strict):
    explanation: str = Field(min_length=8, max_length=300)
    reason: str = Field(min_length=8, max_length=400)
    supporting_ids: list[str] = Field(min_length=1, max_length=5)
    check: str = Field(min_length=8, max_length=300)


class LeadOutput(Strict):
    leads: list[SuggestedLead] = Field(default_factory=list, max_length=3)


class AnswerSentence(Strict):
    text: str = Field(min_length=2, max_length=400)
    cites: list[str] = Field(min_length=1, max_length=6)


class AnswerOutput(Strict):
    sentences: list[AnswerSentence] = Field(default_factory=list, max_length=5)
    missing: str | None = Field(default=None, max_length=240)


class NarrativeSentence(Strict):
    cites: list[str] = Field(
        default_factory=list,
        max_length=8,
        json_schema_extra={"items": {"type": "string", "pattern": "^C[0-9]+$"}, "minItems": 1},
    )
    text: SkipJsonSchema[str] = Field(default="", max_length=400)
    quotes: SkipJsonSchema[list[str]] = Field(default_factory=list, max_length=4)


class NarratorOutput(Strict):
    sentences: list[NarrativeSentence] = Field(min_length=1, max_length=8)


def ask_for_the_weakest(schema: dict[str, Any]) -> None:
    schema["required"] = [*schema.get("required", []), "weakest_premise", "weakest_reason"]


class AdviserOutput(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=ask_for_the_weakest)

    risks: list[str] = Field(default_factory=list, max_length=6)
    validation: list[str] = Field(default_factory=list, max_length=8)
    proposed_grade: Literal["High", "Medium", "Low"]
    weakest_premise: str | None = Field(default=None, max_length=12)
    weakest_reason: Literal["a_record_conflicts", "a_record_is_missing", "none"] = "none"
    weakest_evidence_ids: list[str] = Field(default_factory=list, max_length=4)
    response_type: SkipJsonSchema[
        Literal[
            "code_change",
            "config_change",
            "permission_review",
            "infrastructure_correction",
            "data_reconciliation",
            "wait_and_recheck",
            "escalation",
            "collect_evidence",
            "monitor_review",
        ]
        | None
    ] = None
    scope: SkipJsonSchema[str | None] = None
    target: SkipJsonSchema[str | None] = None
    description: SkipJsonSchema[str] = ""
    before_after: SkipJsonSchema[str | None] = None
    rollback: SkipJsonSchema[str] = ""
    assumptions: SkipJsonSchema[list[str]] = Field(default_factory=list, max_length=6)
    prerequisites: SkipJsonSchema[list[str]] = Field(default_factory=list, max_length=6)
    owner: SkipJsonSchema[str | None] = None
    evidence_ids: SkipJsonSchema[list[str]] = Field(default_factory=list)
