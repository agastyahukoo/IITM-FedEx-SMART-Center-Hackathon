from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

ROLE_NAMES = frozenset(
    {
        "alert_asset",
        "failing_component",
        "failing_pipeline",
        "failing_job",
        "healthy_job",
        "input_table",
        "producer",
        "reader_file",
        "alert_stream",
    }
)
VALUE_NAMES = frozenset({"failure_line", "reader_revision", "previous_revision"})


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capability: str
    role: str
    known_revision: str | None = None
    parameters: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def roles_exist(self) -> "Check":
        if self.role not in ROLE_NAMES:
            raise ValueError(f"unknown role {self.role!r}")
        for template in [self.known_revision or "", *self.parameters.values()]:
            if template.startswith("{") and template.strip("{}") not in VALUE_NAMES:
                raise ValueError(f"unknown placeholder {template!r}")
        return self


class Mechanism(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    description: str
    expected_observations: list[str]
    contradicting_observations: list[str] = Field(default_factory=list)
    corroborating_observations: list[str] = Field(default_factory=list)
    trigger_observations: list[str] = Field(default_factory=list)
    confirming_checks: list[Check] = Field(default_factory=list)
    disconfirming_checks: list[Check] = Field(default_factory=list)


class Redirect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    when: str
    to: str
    note: str = ""


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_response_types: list[str]
    required_fields: list[str] = Field(default_factory=list)
    safety_conditions: list[str] = Field(default_factory=list)


class AppliesTo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource_types: list[str]


class Playbook(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    version: str
    name: str
    description: str
    failure_class: str
    applies_to: AppliesTo
    routing: list[str]
    minimum_observations: list[str] = Field(default_factory=list)
    first_comparison: str
    mechanisms: list[Mechanism]
    redirects: list[Redirect] = Field(default_factory=list)
    allowed_capabilities: list[str]
    fallback_checks: list[Check] = Field(default_factory=list)
    proposal: Proposal

    def all_fact_ids(self) -> set[str]:
        facts: set[str] = set(self.minimum_observations)
        for mechanism in self.mechanisms:
            facts.update(
                mechanism.expected_observations,
                mechanism.contradicting_observations,
                mechanism.corroborating_observations,
            )
        facts.update(r.when for r in self.redirects)
        return facts


def describe(playbook: Playbook) -> dict[str, Any]:
    return {
        "id": playbook.id,
        "version": playbook.version,
        "name": playbook.name,
        "description": playbook.description,
    }
