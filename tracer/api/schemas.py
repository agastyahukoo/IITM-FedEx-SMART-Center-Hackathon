from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class FirstAccountIn(LoginIn):
    token: str = Field(max_length=200)


class SessionOut(BaseModel):
    username: str
    role: str
    csrf_token: str
    default_password: bool = False
    default_accounts: list[str] = []
    idle_minutes: int
    federated: bool = False


class LoginInfo(BaseModel):
    mode: Literal["local", "sso", "both"]
    demo_hint: str | None
    sso_label: str | None = None


class AccountOut(BaseModel):
    username: str
    role: str
    active: bool
    federated: bool


class PasswordIn(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


class ResetIn(BaseModel):
    new_password: str = Field(max_length=200)


class BundleOut(BaseModel):
    bundle_handle: str
    label: str
    environment: str
    alert_rule: str | None = None
    alert_asset: str | None = None


class RunAccepted(BaseModel):
    incident_id: str
    run_id: str
    duplicate: bool = False


class ProjectOut(BaseModel):
    project: str
    monitored: bool
    checked_at: datetime | None = None
    note: str | None = None


class ReportIn(BaseModel):
    project: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=8, max_length=2000)


class IncidentRow(BaseModel):
    incident_id: str
    environment: str
    status: str
    created_at: datetime
    severity: str | None = None
    asset: str | None = None
    signal_count: int = 1
    first_observed: datetime | None = None
    deadline: datetime | None = None
    stage: str | None = None
    failure_class: str | None = None
    component: str | None = None
    headline: str | None = None
    review_status: str = "none"
    review_subject: Literal["recommendation", "assessment"] | None = None
    current_revision: int | None = None


class IncidentPage(BaseModel):
    items: list[IncidentRow]
    next_cursor: str | None = None
    all_count: int
    pending_count: int
    active_count: int


class IncidentDetail(IncidentRow):
    latest_event_seq: int = 0
    active_run_id: str | None = None
    revisions: list[int] = []
    signals: list[dict[str, Any]] = []


class EvidenceOut(BaseModel):
    evidence_id: str
    capability: str
    source_type: str
    locator: dict[str, Any]
    origin_key: str
    origin_group: str | None
    event_time: datetime | None
    observation_time: datetime | None
    retrieval_time: datetime
    original_offset: str | None
    revision: str | None
    units: dict[str, str]
    values: dict[str, Any]
    excerpt: str | None
    excerpt_omitted_reason: str | None
    sha256: str
    redactions: list[str]
    flags: list[dict[str, Any]]
    resource_display_name: str | None = None
    availability: str = "available"


class EventOut(BaseModel):
    seq: int
    ts: datetime
    stage: str
    type: str
    payload: dict[str, Any]


class ReviewIn(BaseModel):
    fingerprint: str
    expected_revision: int
    idempotency_key: str = Field(min_length=8, max_length=100)
    decision: str
    reason: str | None = Field(default=None, max_length=2000)
    question: str | None = Field(default=None, max_length=2000)
