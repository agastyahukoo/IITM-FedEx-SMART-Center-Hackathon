from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator

SCHEMA_VERSION = "1.0"


class TracerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=False)
    schema_version: str = SCHEMA_VERSION

    @field_validator("*", mode="after")
    @classmethod
    def _utc_only(cls, value: object) -> object:
        if isinstance(value, datetime) and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("timestamps must be timezone-aware")
        return value


class IncidentStatus(StrEnum):
    queued = "queued"
    investigating = "investigating"
    awaiting_review = "awaiting_review"
    closed = "closed"


class RunStatus(StrEnum):
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"


class Stage(StrEnum):
    observe = "observe"
    investigate = "investigate"
    diagnose = "diagnose"
    recommend = "recommend"
    prepare = "prepare"


class SourceOutcome(StrEnum):
    ok = "ok"
    empty = "empty"
    denied = "denied"
    unavailable = "unavailable"
    partial = "partial"
    timeout = "timeout"
    unsupported = "unsupported"
    pagination_incomplete = "pagination_incomplete"


class Verdict(StrEnum):
    real = "REAL"
    recovered = "RECOVERED"
    false_alarm = "FALSE_ALARM"
    inconclusive = "INCONCLUSIVE"

    @property
    def needs_diagnosis(self) -> bool:
        return self in {Verdict.real, Verdict.recovered}


class Grade(StrEnum):
    high = "High"
    medium = "Medium"
    low = "Low"

    @property
    def rank(self) -> int:
        return {"High": 3, "Medium": 2, "Low": 1}[self.value]


class Severity(StrEnum):
    s1 = "S1"
    s2 = "S2"
    s3 = "S3"
    s4 = "S4"
    unassessed = "Unassessed"
    none = "None"


class Criticality(StrEnum):
    critical = "critical"
    standard = "standard"
    noncritical = "noncritical"
    unknown = "unknown"
