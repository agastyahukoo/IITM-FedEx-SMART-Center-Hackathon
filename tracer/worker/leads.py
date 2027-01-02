"""Where the rules find no cause, the model may suggest what to look at next.

A lead is never a conclusion: it does not touch the verdict, the cause, the grade or the advice. Each one has to
cite records of this incident, and every name and number in it has to appear in the records it cites.
"""

import json
from typing import Any

from tracer.domain.evidence import Evidence
from tracer.domain.package import AiRole, Lead, RoleDecision
from tracer.domain.reasoning import HypothesisStatus
from tracer.model.prompts import trusted
from tracer.model.schemas import LeadOutput, SuggestedLead
from tracer.model.structured import attempt_of, call_structured, model_fallback
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.grounding import sentences_of, unsupported
from tracer.worker.state import WorkflowState

MOST_RECORDS = 14
EXCERPT = 280
MOST_ADDED = 2
FIRST = (
    "service_log",
    "task_run",
    "deployment_event",
    "metric_sample",
    "repo_file",
    "config_snapshot",
    "provider_incident",
)


def worth_reading(ctx: RunContext, state: WorkflowState) -> list[Evidence]:
    """Records on the failing component first, then those that say the most about a failure."""
    place = state.locations.get("first_failing_component")
    trigger = set(state.locations.get("trigger_evidence_ids", []))

    def order(record: Evidence) -> tuple[bool, bool, int]:
        kind = record.source_type
        rank = FIRST.index(kind) if kind in FIRST else len(FIRST)
        return (record.evidence_id not in trigger, place not in record.values.values(), rank)

    return sorted((e for e in ctx.book.items.values() if e.excerpt), key=order)[:MOST_RECORDS]


def written(record: Evidence) -> str:
    """Everything the model was told about a record, so that it may use the same words."""
    when = record.event_time.isoformat(timespec="minutes") if record.event_time else ""
    said = f"{record.evidence_id} {record.source_type} {when} {record.excerpt or ''}"
    return f"{said} {json.dumps(record.values, default=str)}"


def problem_with(lead: SuggestedLead, cites: list[str], offered: dict[str, Evidence]) -> str | None:
    cited = " ".join(written(offered[i]) for i in cites)
    everything = " ".join(written(e) for e in offered.values())
    problems = [unsupported(s, cited) for s in sentences_of(lead.reason)]
    problems += [
        unsupported_names(s, everything) for t in (lead.explanation, lead.check) for s in sentences_of(t)
    ]
    return next((p for p in problems if p), None)


def checked(lead: SuggestedLead, offered: dict[str, Evidence]) -> tuple[list[str], str | None]:
    """The records that hold what the lead names, or the reason to discard it.

    Small models often name a record they forget to cite. It is added when it holds the missing name. A missing
    number is never looked up this way, because the same number can stand for something else in another record.
    """
    cites = [i for i in dict.fromkeys(lead.supporting_ids) if i in offered]
    if not cites:
        return cites, "it cites no record that was given to it"
    problem = problem_with(lead, cites, offered)
    for _ in range(MOST_ADDED):
        if problem is None or not problem.endswith("does not appear in the cited evidence"):
            break
        name = problem.split(" ", 1)[0]
        holder = next((i for i, e in offered.items() if i not in cites and name in written(e)), None)
        if holder is None or problem.startswith("the number"):
            break
        cites.append(holder)
        problem = problem_with(lead, cites, offered)
    return cites, problem


def unsupported_names(text: str, known: str) -> str | None:
    """A suggestion may use its own words, but not invent a name or a number."""
    found = unsupported(text, known)
    return None if found and found.startswith("most of its terms") else found


async def suggest_leads(ctx: RunContext, state: WorkflowState, deps: Deps) -> list[Lead]:
    if not state.diagnosable() or state.cause.get("hypothesis_id") is not None:
        return []
    offered = {e.evidence_id: e for e in worth_reading(ctx, state)}
    if not offered:
        return []
    ruled_out = [h.mechanism for h in state.hypotheses if h.status is HypothesisStatus.rejected]
    payload: dict[str, Any] = {
        "failing_component": state.locations.get("first_failing_component"),
        "what_the_rules_lack": [str(m) for m in state.cause.get("missing", [])][:3],
        "ruled_out": [trusted(m) for m in dict.fromkeys(ruled_out)],
        "records": [
            {
                "id": e.evidence_id,
                "type": trusted(e.source_type),
                "time": trusted(e.event_time.isoformat(timespec="minutes")) if e.event_time else None,
                "text": (e.excerpt or "")[:EXCERPT],
            }
            for e in offered.values()
        ],
    }
    result = await call_structured(
        deps.model,
        deps.prompts,
        ctx.budget,
        ctx.trace,
        "lead",
        payload,
        LeadOutput,
        "What could explain this failure, and how could a person confirm it?",
    )
    if result.value is None:
        model_fallback(state, "lead", result, "no leads; the report lists what the rules were missing")
        return []
    kept: list[Lead] = []
    refused: list[dict[str, str]] = []
    for number, lead in enumerate(result.value.leads, 1):
        cites, problem = checked(lead, offered)
        if problem:
            refused.append({"lead": str(number), "reason": problem})
            ctx.trace.emit("claim_rejected", detail={"lead": number, "reason": problem})
        else:
            kept.append(
                Lead(
                    explanation=lead.explanation.strip(),
                    reason=lead.reason.strip(),
                    check=lead.check.strip(),
                    evidence_ids=cites,
                )
            )
    effect = f"{len(kept)} leads to check, shown apart from the conclusion" if kept else "none"
    state.ai_roles.append(
        AiRole(
            role="lead",
            status="used" if kept or not refused else "rejected",
            summary=f"{len(kept)} leads suggested, {len(refused)} discarded because the records do not support them",
            accepted=len(kept),
            rejected=len(refused),
            decision=RoleDecision(
                result_ids=sorted({i for lead in kept for i in lead.evidence_ids}),
                accepted=[lead.explanation[:120] for lead in kept],
                rejected=refused,
                reason="a lead may only name what the records it cites name, and it decides nothing",
                effect=effect,
                attempts=[
                    attempt_of(
                        "suggest_leads", result, rejected=[r["reason"] for r in refused], consequence=effect
                    )
                ],
            ),
        )
    )
    return kept
