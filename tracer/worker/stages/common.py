from datetime import datetime
from typing import Any

from tracer.common.timeutil import parse_ts
from tracer.domain.evidence import Evidence
from tracer.domain.graph import EdgeKind
from tracer.worker.analysis.lateness import DeliveryPolicy
from tracer.worker.analysis.runs import attempts_for, failed_records
from tracer.worker.book import EvidenceBook
from tracer.worker.state import WorkflowState


def policy_from(book: EvidenceBook, asset: str) -> tuple[DeliveryPolicy, list[str]] | None:
    policies = [e for e in book.of_type("delivery_policy") if e.values.get("asset") == asset]
    if not policies:
        return None
    chosen = policies[-1]
    values = chosen.values
    windows = [
        (parse_ts(w.values["start"]), parse_ts(w.values["end"]))
        for w in book.of_type("maintenance_window")
        if w.values.get("asset") == asset
    ]
    policy = DeliveryPolicy(
        values["policy_id"],
        int(values["cadence_minutes"]),
        int(values.get("grace_minutes", 0)),
        values.get("timezone", "UTC"),
        values.get("anchor", "00:00"),
        tuple(windows),
    )
    ids = [
        chosen.evidence_id,
        *[w.evidence_id for w in book.of_type("maintenance_window") if w.values.get("asset") == asset],
    ]
    return policy, ids


def latest_sample(samples: list[Evidence], at: datetime) -> Evidence | None:
    eligible = [s for s in samples if s.event_time and s.event_time <= at]
    return eligible[-1] if eligible else None


def task_status_for_batch(book: EvidenceBook, task: str, batch: datetime) -> Evidence | None:
    tried = attempts_for(book, task, batch)
    return tried[-1].record if tried and tried[-1].state != "conflict" else None


def first_failed_attempt(book: EvidenceBook, task: str, batch: datetime) -> Evidence | None:
    return next(iter(failed_records(attempts_for(book, task, batch))), None)


def edge_dict(source: str, target: str, kind: str, verified: bool, evidence_id: str) -> dict[str, Any]:
    return {
        "from": source,
        "to": target,
        "kind": kind,
        "verification": "verified" if verified else "candidate",
        "evidence_ids": [evidence_id],
    }


EDGE_KINDS = {k.value for k in EdgeKind}


def merge_lineage(book: EvidenceBook, state: WorkflowState) -> None:
    for edge in book.of_type("lineage_edge"):
        item = edge_dict(
            edge.values["from"],
            edge.values["to"],
            kind if (kind := str(edge.values.get("kind"))) in EDGE_KINDS else EdgeKind.data.value,
            bool(edge.values.get("verified")),
            edge.evidence_id,
        )
        if not any(e["from"] == item["from"] and e["to"] == item["to"] for e in state.edges):
            state.edges.append(item)
