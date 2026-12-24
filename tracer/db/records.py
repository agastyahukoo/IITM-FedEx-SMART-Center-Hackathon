from typing import Any

from sqlalchemy.engine import RowMapping

from tracer.domain.evidence import Evidence

EVIDENCE_FIELDS = (
    "evidence_id",
    "incident_id",
    "capability",
    "source_type",
    "locator",
    "origin_key",
    "origin_group",
    "event_time",
    "observation_time",
    "retrieval_time",
    "original_offset",
    "clock_uncertainty_ms",
    "revision",
    "units",
    "values",
    "excerpt",
    "excerpt_omitted_reason",
    "sha256",
    "redactions",
    "flags",
    "retrieved_by_attempt",
    "resource_handle",
    "run_id",
)


def row_to_evidence(row: RowMapping | dict[str, Any]) -> Evidence:
    return Evidence(**{name: row[name] for name in EVIDENCE_FIELDS})
