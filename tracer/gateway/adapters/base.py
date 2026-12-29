from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from tracer.domain.base import SourceOutcome


@dataclass
class Discovery:
    display_name: str
    resource_type: str
    identity: dict[str, Any] = field(default_factory=dict)


@dataclass
class RawRecord:
    source_type: str
    locator: dict[str, Any]
    fields: dict[str, Any]
    allow: list[str]
    text_fields: list[str]
    origin_key: str
    event_time: datetime | None = None
    observation_time: datetime | None = None
    original_offset: str | None = None
    revision: str | None = None
    units: dict[str, str] = field(default_factory=dict)
    discovered: list[Discovery] = field(default_factory=list)
    injection_profile: str = "text"
    collapse_group: dict[str, Any] | None = None
    locator_key: dict[str, Any] | None = None


@dataclass
class AdapterResult:
    outcome: SourceOutcome
    records: list[RawRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    truncated: bool = False
    next_offset: int | None = None
    bytes_read: int = 0


@dataclass
class ReadQuery:
    capability: str
    identity: dict[str, Any]
    window_start: datetime
    window_end: datetime
    cutoff: datetime
    limit: int
    offset: int = 0
    known_revision: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)


class SourceAdapter(Protocol):
    def read(self, query: ReadQuery) -> AdapterResult: ...
