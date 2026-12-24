from tracer.domain.reasoning import (
    AffectedComponent,
    ChangeKind,
    Recommendation,
    RecommendationStatus,
    ResponseType,
)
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


def complete(rec: Recommendation, state: WorkflowState, unit: str | None) -> Recommendation:
    if rec.status is not RecommendationStatus.proposed_not_applied:
        return rec
    component = str(state.locations.get("first_failing_component") or state.alerting_asset or "the component")
    return rec.model_copy(
        update={
            "affected_components": affected_components(state, component),
            "prerequisites": rec.prerequisites or first_steps(rec, component),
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
