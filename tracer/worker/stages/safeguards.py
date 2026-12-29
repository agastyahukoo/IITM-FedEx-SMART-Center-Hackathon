from tracer.domain.reasoning import (
    AffectedComponent,
    ChangeKind,
    PremiseStage,
    ProposalDecision,
    Recommendation,
    RecommendationStatus,
    ResponseType,
)
from tracer.worker.analysis.acceptance import acceptance
from tracer.worker.analysis.exposure import exposure
from tracer.worker.analysis.facts import FactContext
from tracer.worker.state import WorkflowState

REACH = {
    "confirmed_affected": "already affected by the failure",
    "at_risk": "at risk while the batch is missing",
}
MOST = 12
NOTHING_TO_UNDO = (
    "Nothing needs to be undone, because no code or setting changes. Keep the last verified output marked stale until"
    " the rerun has passed its checks."
)


def affected_components(state: WorkflowState, component: str) -> list[AffectedComponent]:
    found = [
        AffectedComponent(
            name=component,
            effect="failed first; the advice is about this component",
            evidence_ids=sorted(
                {i for c in state.claims if c.on_chain and c.subject == component for i in c.supporting_ids},
                key=lambda i: (i[0], int(i[1:])),
            )[:4],
        )
    ]
    for item in state.impact:
        if item.status != "healthy" and item.evidence_ids:
            found.append(
                AffectedComponent(name=item.asset, effect=REACH[item.status], evidence_ids=item.evidence_ids)
            )
    reached = [component]
    for name in reached:
        for edge in state.edges:
            if edge["from"] == name and edge["verification"] == "verified" and edge["to"] not in reached:
                reached.append(edge["to"])
                found.append(
                    AffectedComponent(
                        name=edge["to"],
                        effect=f"reads what {name} writes",
                        evidence_ids=list(edge.get("evidence_ids") or []),
                    )
                )
    named: dict[str, AffectedComponent] = {}
    for one in found:
        named.setdefault(one.name, one)
    return list(named.values())[:MOST]


def first_steps(rec: Recommendation, component: str) -> list[str]:
    change = rec.proposed_change
    if change is not None and change.revision:
        return [f"The owner confirms that {change.revision} is still the deployed revision"]
    if rec.response_type is ResponseType.wait_and_recheck:
        return [
            f"The output of {component} holds no rows that the failed attempt left for the affected batch"
        ]
    if rec.response_type is ResponseType.data_reconciliation:
        return ["The affected batch is kept apart, so that nothing reads it before the checks are done"]
    if rec.response_type is ResponseType.escalation:
        return [f"An owner is named who accepts the case and decides when {component} is rerun"]
    return [f"The owner of {component} agrees to the change before it is made"]


def stop_conditions(rec: Recommendation, component: str, unit: str | None) -> list[str]:
    change, kind = rec.proposed_change, rec.response_type
    stops = []
    if change is not None and change.kind is ChangeKind.code_patch and change.file:
        deployed = change.revision or "the one shown here"
        stops.append(
            f"Stop if the deployed revision of {change.file} is not {deployed}: the lines may differ from those shown."
        )
    elif change is not None and change.setting:
        where = f" on {change.resource}" if change.resource else ""
        stops.append(
            f"Stop if {change.setting}{where} no longer has the value this advice starts from: someone has changed it since."
        )
    elif change is not None and change.kind is ChangeKind.dependency_version:
        stops.append(
            f"Stop if {change.resource} is no longer at the version this advice starts from: someone has changed it since."
        )
    if kind is ResponseType.permission_review:
        stops.append(f"Stop if the owner says that the access {component} has now is intended.")
    if kind is ResponseType.wait_and_recheck:
        return [
            f"Stop waiting and ask the owner if the input of {component} is still incomplete when the next batch is due.",
            f"Stop before the rerun if the output of {component} already holds rows of the affected batch.",
        ]
    if kind is ResponseType.data_reconciliation:
        stops.append("Stop if the owner of the data confirms that the values are right.")
    if kind is ResponseType.escalation and change is None and not rec.stop_conditions:
        stops.append(
            "Stop if the owner finds a cause that this package does not name; add that record and investigate again."
        )
    stops.append(
        f"Stop if {component} fails again in a separate run of the affected batch, with this error or another one."
    )
    amounts = f"totals in {unit}" if unit else "totals"
    stops.append(
        f"Stop before the batch is released if a key is missing or repeated, or if {amounts}, row counts or a null rate"
        " do not match the source batch and no record explains the difference."
    )
    return stops


def to_confirm(decision: ProposalDecision, already: list[str]) -> list[str]:
    asked = [p.needed for p in decision.premises if p.stage is PremiseStage.before_applying and p.needed]
    return [a for a in dict.fromkeys(asked) if a not in already]


def lowered(text: str) -> str:
    return text[:1].lower() + text[1:]


def listed(lines: list[int]) -> str:
    return ", ".join(str(n) for n in lines[:6])


def withhold(rec: Recommendation, component: str, decision: ProposalDecision) -> Recommendation:
    blocked = [p for p in decision.premises if p.blocks]
    needed = list(dict.fromkeys(p.needed for p in blocked if p.needed))
    asks = f" This would settle it: {'; '.join(lowered(n) for n in needed[:3])}." if needed else ""
    scope = decision.scope
    place = (scope.file or scope.setting or scope.resource) if scope else None
    where = (
        f", line{'s' if len(scope.lines) > 1 else ''} {listed(scope.lines)}" if scope and scope.lines else ""
    )
    version = f" in revision {scope.revision}" if scope and scope.file and scope.revision else ""
    look = f" The place for its owner to look at is {place}{where}{version}." if place else ""
    return rec.model_copy(
        update={
            "response_type": ResponseType.collect_evidence,
            "status": RecommendationStatus.withheld_pending_evidence,
            "target": component,
            "description": f"No change to {component} is proposed, because {'; '.join(decision.reasons[:3])}.{asks}{look}",
            "withheld_reason": "; ".join(decision.reasons),
            "before_after": None,
            "proposed_change": None,
            "affected_components": [],
            "exposure": None,
            "acceptance": [],
            "stop_conditions": [],
            "assumptions": [],
            "prerequisites": needed,
            "risks": [
                "Acting before this is settled can change values or access that no job reports as wrong."
            ],
            "validation": [f"Proposed check: obtain {lowered(n)}" for n in needed]
            or ["Proposed check: read the missing records and rerun the investigation"],
            "rollback": "Nothing is changed by this advice.",
            "decision": decision.model_copy(update={"outcome": "withheld"}),
        }
    )


def complete(
    rec: Recommendation, fc: FactContext, unit: str | None, decision: ProposalDecision
) -> Recommendation:
    if rec.status is not RecommendationStatus.proposed_not_applied:
        return rec
    state = fc.state
    component = str(state.locations.get("first_failing_component") or state.alerting_asset or "the component")
    steps = rec.prerequisites or first_steps(rec, component)
    if rec.response_type in {ResponseType.wait_and_recheck, ResponseType.data_reconciliation}:
        steps = [
            *steps,
            f"Before retrying, {rec.owner or f'the owner of {component}'} verifies the affected batch key, "
            "checks for partial writes, and confirms that repeating the operation cannot duplicate published output",
        ]
    return rec.model_copy(
        update={
            "affected_components": affected_components(state, component),
            "exposure": exposure(fc.book, state, rec.proposed_change, component)
            if rec.proposed_change
            else None,
            "acceptance": acceptance(fc, rec, component),
            "prerequisites": [*steps, *to_confirm(decision, steps)],
            "stop_conditions": [*rec.stop_conditions, *stop_conditions(rec, component, unit)],
        }
    )


def lacking(rec: Recommendation) -> list[str]:
    if rec.status is not RecommendationStatus.proposed_not_applied:
        return []
    parts = {
        "affected components": rec.affected_components,
        "risks": rec.risks,
        "prerequisites": rec.prerequisites,
        "checks": rec.validation,
        "stop conditions": rec.stop_conditions,
        "rollback": rec.rollback.strip(),
    }
    return [f"the proposal names no {name}" for name, value in parts.items() if not value]
