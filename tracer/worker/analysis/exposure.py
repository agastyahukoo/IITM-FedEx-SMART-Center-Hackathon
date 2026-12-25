"""Who a proposed change would reach, starting at the place it edits.

This is a different question from who the incident hurt: a healthy consumer of the same output is exposed to the
change although nothing is wrong with it now.
"""

from collections import deque
from typing import Literal

from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ChangeExposure, ChangeKind, ExposedAsset, ProposedChange
from tracer.worker.analysis.runs import attempts_for
from tracer.worker.analysis.severity import criticality_of
from tracer.worker.book import EvidenceBook
from tracer.worker.state import WorkflowState

SHOWN, REACH = 8, 200
RANK = {"critical": 0, "high": 1, "unknown": 2, "standard": 3, "low": 4}
CONSUMERS = {"dashboard", "extract"}
State = Literal["hurt", "at_risk", "healthy", "unknown"]


def starts(book: EvidenceBook, change: ProposedChange, component: str) -> tuple[list[str], str | None]:
    """The steps that would run differently, and what could not be told about them."""
    if change.kind is ChangeKind.code_patch:
        users = {
            str(j.values.get("task"))
            for j in book.of_type("warehouse_job")
            if (j.values.get("query_file") or {}).get("path") == change.file and j.values.get("task")
        }
        return sorted(users | {component}), None
    if change.kind is ChangeKind.access_binding:
        return [
            component
        ], f"No record says what else would use the access that {change.resource} grants again."
    resource = str(change.resource or component)
    own = {
        str(r.values["task"])
        for r in book.of_type("task_run")
        if resource in {r.values.get("pipeline"), r.values.get("task")} and r.values.get("task")
    }
    if own:
        return sorted(own), None
    return [resource, component] if resource != component else [component], (
        f"No run record shows which steps use {resource}."
    )


def standing(book: EvidenceBook, state: WorkflowState, name: str) -> tuple[State, str, list[str]]:
    for item in state.impact:
        if item.asset == name and item.status != "healthy":
            hurt = item.status == "confirmed_affected"
            return ("hurt" if hurt else "at_risk"), item.reason, item.evidence_ids
    tried = attempts_for(book, name, state.target_batch)
    if tried:
        last = tried[-1]
        if last.state == "success":
            return "healthy", "it succeeded for the affected batch and would receive the change", last.ids
        if last.state == "failed":
            return "hurt", "it failed for the affected batch", last.ids
    if name in state.healthy_nodes:
        return "healthy", "it was proven healthy for the affected batch and would receive the change", []
    return "unknown", "no record says how it is now", []


def exposure(
    book: EvidenceBook, state: WorkflowState, change: ProposedChange, component: str
) -> ChangeExposure:
    first, open_point = starts(book, change, component)
    unknown = [open_point] if open_point else []
    follows: dict[str, list[dict[str, object]]] = {}
    for edge in state.edges:
        follows.setdefault(str(edge["from"]), []).append(edge)
    distance = dict.fromkeys(first, 0)
    path: dict[str, list[str]] = {name: [] for name in first}
    queue = deque(first)
    unverified = set()
    while queue and len(distance) < REACH:
        name = queue.popleft()
        for edge in sorted(follows.get(name, []), key=lambda e: str(e["to"])):
            to = str(edge["to"])
            if edge["verification"] != "verified":
                unverified.add(to)
            elif to not in distance:
                distance[to] = distance[name] + 1
                path[to] = [str(i) for i in edge.get("evidence_ids") or []]  # type: ignore[attr-defined]
                queue.append(to)
    if left := sorted(unverified - set(distance)):
        unknown.append(f"A link to {', '.join(left[:4])} is recorded but not verified.")
    if not any(distance.values()):
        unknown.append("No verified lineage leads on from the change, so its consumers are not known.")
    catalog: dict[str, Evidence] = {str(e.values.get("name")): e for e in book.of_type("asset_catalog")}
    assets = []
    for name, steps in distance.items():
        entry, handle = catalog.get(name), book.handle_by_name(name)
        state_now, effect, ids = standing(book, state, name)
        kind = str(entry.values.get("type")) if entry else handle.resource_type if handle else "unknown"
        assets.append(
            ExposedAsset(
                name=name,
                asset_type=kind,
                criticality=criticality_of(entry.values.get("criticality")) if entry else "unknown",
                distance=steps,
                state=state_now,
                effect=effect,
                evidence_ids=list(
                    dict.fromkeys([*path[name], *ids, *([entry.evidence_id] if entry else [])])
                )[:6],
            )
        )
    assets.sort(key=lambda a: (RANK.get(a.criticality, 2), a.asset_type not in CONSUMERS, a.distance, a.name))
    return ChangeExposure(
        target=str(change.file or change.setting or change.resource or component),
        starts_at=first,
        assets=assets[:SHOWN],
        reached=len(assets),
        truncated=len(assets) > SHOWN or len(distance) >= REACH,
        unknown=unknown,
    )
