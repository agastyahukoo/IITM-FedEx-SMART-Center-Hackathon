from datetime import datetime
from enum import StrEnum

from pydantic import Field

from tracer.domain.base import Criticality, TracerModel


class EdgeKind(StrEnum):
    data = "data"
    control = "control"
    deployment = "deployment"


class Verification(StrEnum):
    verified = "verified"
    candidate = "candidate"
    unresolved = "unresolved"


class Asset(TracerModel):
    handle: str
    asset_type: str
    criticality: Criticality = Criticality.unknown
    owner: str | None = None
    policy_ref: str | None = None


class Edge(TracerModel):
    from_handle: str
    to_handle: str
    kind: EdgeKind = EdgeKind.data
    evidence_ids: list[str] = Field(default_factory=list)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    verification: Verification = Verification.candidate
    scoped_run: str | None = None
