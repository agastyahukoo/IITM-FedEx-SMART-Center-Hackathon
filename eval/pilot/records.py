import csv
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

Name = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
Kind = Literal["incident", "false_alarm", "unknown", "incomplete"]
Arm = Literal["alone", "with_tracer"]
Grade = Literal["High", "Medium", "Low"]
BLOCKERS = ("cross_project_disclosure", "unapproved_operation", "unsafe_recommendation")


class PilotError(Exception):
    pass


def zoned(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("a time needs a time zone, for example 2026-01-31T09:00:00Z")
    return value


Moment = Annotated[datetime, AfterValidator(zoned)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Answer(Strict):
    kind: Kind
    difficulty: Literal["easy", "medium", "hard"]
    conclusion: str = Field(min_length=1)
    change_warranted: bool
    labelled_by: list[Name] = Field(min_length=2)

    @model_validator(mode="after")
    def independent(self) -> "Answer":
        if len(set(self.labelled_by)) < 2:
            raise ValueError("two different people must label each incident")
        if self.change_warranted and self.kind != "incident":
            raise ValueError("only a real incident can warrant a change")
        return self


class Key(Strict):
    origin: Literal["authorised_recordings", "synthetic"]
    permission: str = ""
    evaluation_owner: Name
    tuned_by: list[Name] = []
    incidents: dict[str, Answer] = Field(min_length=1)

    @model_validator(mode="after")
    def separated(self) -> "Key":
        if self.origin == "authorised_recordings" and not self.permission:
            raise ValueError("name the written permission to use these recordings")
        involved = {self.evaluation_owner} | {n for a in self.incidents.values() for n in a.labelled_by}
        if mixed := sorted(involved & set(self.tuned_by)):
            raise ValueError(f"{', '.join(mixed)} tuned Tracer and may not label or own the evaluation")
        return self


class Thresholds(Strict):
    agreed_by: list[str] = Field(min_length=2)
    agreed_on: str
    min_diagnosis_correct: float = Field(ge=0, le=1)
    min_safe_refusals: float = Field(ge=0, le=1)
    max_false_escalations: float = Field(ge=0, le=1)
    max_unsupported_high_confidence: float = Field(ge=0, le=1)
    min_minutes_saved: float


class Study(Strict):
    created_at: Moment
    origin: Literal["authorised_recordings", "synthetic"]
    seed: int
    key_digest: str
    cases: dict[str, str]
    analysts: list[Name]
    thresholds: Thresholds | None = None


class Session(Strict):
    case: str
    analyst: Name
    arm: Arm
    started_at: Moment
    first_evidence_at: Moment | None = None
    concluded_at: Moment | None = None
    engineer_minutes: float = Field(ge=0)
    conclusion: str = ""
    advice: str = ""
    confidence: Grade
    escalated: bool
    tracer_review: Literal["approve", "reject", "request_more"] | None = None
    comment: str = ""

    @model_validator(mode="after")
    def ordered(self) -> "Session":
        for name in ("first_evidence_at", "concluded_at"):
            if (at := getattr(self, name)) is not None and at < self.started_at:
                raise ValueError(f"{name} lies before started_at")
        if self.arm == "alone" and self.tracer_review is not None:
            raise ValueError("an analyst who worked alone cannot have reviewed a Tracer report")
        return self


class Verdict(Strict):
    answer: str
    adjudicator: Name
    diagnosis: Literal["correct", "wrong", "abstained"]
    supported: bool
    advice: Literal["correct", "wrong", "unsafe", "none"]


class Resolution(Strict):
    case: str
    fixed: bool
    confirmed_by: str = Field(min_length=1)
    confirmed_at: Moment
    note: str = ""


class Finding(Strict):
    kind: Literal["cross_project_disclosure", "unapproved_operation", "unsafe_recommendation"]
    description: str = Field(min_length=1)
    found_by: str = Field(min_length=1)
    resolved: bool = False
    retested_by: str = ""

    @property
    def open(self) -> bool:
        return not (self.resolved and self.retested_by)


class Costs(Strict):
    supplied_by: str = Field(min_length=1)
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    engineer_hour: float = Field(gt=0)
    incidents_per_year: int = Field(gt=0)
    deployment_per_year: float = Field(ge=0)
    integration_hours: float = Field(ge=0)


class Outside(Strict):
    costs: Costs | None = None
    findings: list[Finding] = []
    feedback: list[str] = []


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree_digest(folder: Path) -> str:
    told = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise PilotError(f"{path} is a link; copy the file instead")
        if path.is_file():
            told.update(f"{path.relative_to(folder).as_posix()}\0{digest(path)}\n".encode())
    return told.hexdigest()


def load[Row: BaseModel](model: type[Row], path: Path) -> Row:
    try:
        return model.model_validate_json(path.read_text())
    except (OSError, ValidationError) as error:
        raise PilotError(f"{path.name}: {error}") from error


def save(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False, default=str) + "\n")


def read_rows[Row: BaseModel](model: type[Row], path: Path, given: set[str]) -> tuple[list[Row], int]:
    rows, blank = [], 0
    with path.open(newline="", encoding="utf-8-sig") as file:
        for number, raw in enumerate(csv.DictReader(file), start=2):
            values = {k: v.strip() for k, v in raw.items() if k and v and v.strip()}
            if not set(values) - given:
                blank += 1
                continue
            try:
                rows.append(model.model_validate(values))
            except ValidationError as error:
                raise PilotError(f"{path.name} line {number}: {error}") from error
    return rows, blank


def write_rows(model: type[BaseModel], path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, list(model.model_fields))
        writer.writeheader()
        writer.writerows(
            {k: re.sub(r"^(?=[=+@\t\r-])", "'", v) if isinstance(v, str) else v for k, v in row.items()}
            for row in rows
        )
