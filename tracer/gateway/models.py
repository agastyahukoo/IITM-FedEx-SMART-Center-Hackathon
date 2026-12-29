from typing import Any

from tracer.domain.base import TracerModel
from tracer.domain.cases import HandleView


class OpenResponse(TracerModel):
    incident_id: str
    environment: str
    project: str = "unknown"
    primary_alert_id: str | None
    handles: list[HandleView]
    coverage_notes: list[str] = []
    collection: dict[str, Any] | None = None
